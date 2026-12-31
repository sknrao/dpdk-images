#!/usr/bin/env python3
"""Validate build specs against the schema (README.md) and compat-matrix.yaml.

Usage: validate.py [--matrix FILE] SPEC [SPEC ...]

Exits 0 if every spec is valid, 1 otherwise. Requires PyYAML.
"""

import argparse
import re
import sys
from fnmatch import fnmatchcase
from pathlib import Path

import yaml

DEFAULT_MATRIX = Path(__file__).resolve().parent.parent / "compat-matrix.yaml"

REQUIRED = ("base_os", "dpdk_version", "compiler", "cpu_instruction_set", "image_name")
OPTIONAL = (
    "enable_drivers",
    "disable_drivers",
    "extra_meson_options",
    "ipsec_mb_version",
    "extra_tools",
    "tag",
)
STRING_FIELDS = REQUIRED + ("ipsec_mb_version", "tag")
LIST_FIELDS = ("enable_drivers", "disable_drivers", "extra_tools")

# Fixed here, not only in the matrix, so editing the matrix cannot allow "native".
INSTRUCTION_SETS = ("generic", "znver3", "znver4", "znver5")

SMOKE_TEST_DRIVER = "net/null"

# Meson options that have a dedicated field or would override the instruction set.
RESERVED_MESON_OPTIONS = {
    "cpu_instruction_set": "use the cpu_instruction_set field",
    "machine": "use the cpu_instruction_set field",
    "platform": "it can override cpu_instruction_set",
    "enable_drivers": "use the enable_drivers field",
    "disable_drivers": "use the disable_drivers field",
    "prefix": "the Dockerfile template sets it",
    "libdir": "the Dockerfile template sets it",
    "bindir": "the Dockerfile template relies on the default",
}

COMPILER_RE = re.compile(r"(gcc|clang)(?:-([1-9]\d*))?")
DRIVER_RE = re.compile(r"[a-z0-9_*]+(/[a-z0-9_*]+)+")
MESON_KEY_RE = re.compile(r"[A-Za-z][A-Za-z0-9_.:-]*")
UNSAFE_VALUE_RE = re.compile(r"[\x00-\x1f\x7f\"'`$\\]")
MACHINE_FLAG_RE = re.compile(r"\bnative\b|-m(?:arch|cpu|tune)\b", re.IGNORECASE)
IMAGE_RE = re.compile(r"[a-z0-9]+(?:(?:\.|__?|-+)[a-z0-9]+)*")
TAG_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}")


class LoadError(Exception):
    """A YAML file could not be read as a mapping."""


class UniqueKeyLoader(yaml.SafeLoader):
    """SafeLoader that rejects duplicate keys instead of keeping the last one."""

    def construct_mapping(self, node, deep=False):
        seen = set()
        for key_node, _ in node.value:
            if isinstance(key_node, yaml.ScalarNode):
                if key_node.value in seen:
                    raise yaml.constructor.ConstructorError(
                        None, None, f"duplicate key '{key_node.value}'", key_node.start_mark
                    )
                seen.add(key_node.value)
        return super().construct_mapping(node, deep)


def load_yaml(path):
    try:
        with open(path, encoding="utf-8") as f:
            data = yaml.load(f, Loader=UniqueKeyLoader)
    except (OSError, UnicodeDecodeError) as e:
        raise LoadError(f"cannot read file: {e}") from e
    except (yaml.YAMLError, ValueError) as e:
        raise LoadError(f"invalid YAML: {e}") from e
    if not isinstance(data, dict):
        raise LoadError("file must contain a YAML mapping")
    return data


def load_matrix(path):
    matrix = load_yaml(path)
    for key, kind in (
        ("dpdk", dict),
        ("ipsec_mb_sha256", dict),
        ("base_os", dict),
        ("cpu_instruction_set", dict),
        ("extra_tools", list),
    ):
        if not isinstance(matrix.get(key), kind):
            raise LoadError(f"missing or malformed section '{key}'")
    return matrix


def join(values):
    return ", ".join(str(v) for v in values)


def resolve_compiler(spec, matrix):
    """Return (name, major version), applying the distro default version."""
    name, version = COMPILER_RE.fullmatch(spec["compiler"]).groups()
    if version is None:
        return name, matrix["base_os"][spec["base_os"]][name]["default"]
    return name, int(version)


def resolve_tag(spec, matrix):
    """Return the spec's tag, deriving one if omitted. The spec must be valid."""
    if "tag" in spec:
        return spec["tag"]
    name, version = resolve_compiler(spec, matrix)
    base_os = spec["base_os"].replace(":", "")
    return f"{spec['dpdk_version']}-{base_os}-{name}{version}-{spec['cpu_instruction_set']}"


def driver_enabled(spec, driver):
    """Whether the spec's driver lists leave this driver enabled."""

    def matches(patterns):
        return any(fnmatchcase(driver, p) for p in patterns)

    enabled = spec.get("enable_drivers")
    return (not enabled or matches(enabled)) and not matches(spec.get("disable_drivers", []))


def check_schema(spec):
    """Check field names, types and formats, without consulting the matrix."""
    errors = []

    for key in spec:
        if key not in REQUIRED + OPTIONAL:
            errors.append(f"{key}: unknown field (allowed: {join(REQUIRED + OPTIONAL)})")
    for key in REQUIRED:
        if key not in spec:
            errors.append(f"{key}: required field is missing")

    def valid_string(key):
        return isinstance(spec.get(key), str) and spec[key] != ""

    for key in STRING_FIELDS:
        if key in spec and not valid_string(key):
            hint = ""
            if isinstance(spec[key], (int, float)):
                hint = '; put it in quotes, e.g. "26.11"'
            errors.append(f"{key}: must be a non-empty string, got {spec[key]!r}{hint}")

    if valid_string("compiler") and not COMPILER_RE.fullmatch(spec["compiler"]):
        errors.append(
            f"compiler: '{spec['compiler']}' is invalid; use gcc or clang, optionally "
            "with a major version, e.g. gcc-13"
        )

    if valid_string("cpu_instruction_set"):
        isa = spec["cpu_instruction_set"]
        if isa == "native":
            errors.append(
                "cpu_instruction_set: 'native' is never allowed, because the image would "
                f"depend on the build machine; use one of: {join(INSTRUCTION_SETS)}"
            )
        elif isa not in INSTRUCTION_SETS:
            errors.append(
                f"cpu_instruction_set: '{isa}' is invalid; use one of: {join(INSTRUCTION_SETS)}"
            )

    if valid_string("image_name") and not (
        IMAGE_RE.fullmatch(spec["image_name"]) and len(spec["image_name"]) <= 255
    ):
        errors.append(
            f"image_name: '{spec['image_name']}' is not a Docker Hub repository name; use "
            "a lowercase name without a namespace, registry or tag, e.g. dpdk"
        )
    if valid_string("tag") and not TAG_RE.fullmatch(spec["tag"]):
        errors.append(
            f"tag: '{spec['tag']}' is not a valid Docker tag (letters, digits, '_', '.', "
            "'-'; at most 128 characters; must not start with '.' or '-')"
        )

    for key in LIST_FIELDS:
        if key not in spec:
            continue
        items = spec[key]
        if not isinstance(items, list) or not all(isinstance(i, str) for i in items):
            errors.append(f"{key}: must be a list of strings; omit the field if unused")
            continue
        for item in sorted({i for i in items if items.count(i) > 1}):
            errors.append(f"{key}: '{item}' is listed more than once")
        if key != "extra_tools":
            for item in items:
                if not DRIVER_RE.fullmatch(item):
                    errors.append(
                        f"{key}: '{item}' is invalid; use class/name, e.g. net/virtio or net/*"
                    )

    enabled, disabled = spec.get("enable_drivers"), spec.get("disable_drivers")
    if isinstance(enabled, list) and isinstance(disabled, list):
        for item in enabled:
            if isinstance(item, str) and item in disabled:
                errors.append(f"disable_drivers: '{item}' is also in enable_drivers")

    if not errors and not driver_enabled(spec, SMOKE_TEST_DRIVER):
        errors.append(
            f"enable_drivers: '{SMOKE_TEST_DRIVER}' must be built, because "
            "scripts/smoke-test.sh uses it; add it here or remove it from disable_drivers"
        )

    if "extra_meson_options" in spec:
        errors += check_meson_options(spec["extra_meson_options"])
    return errors


def check_meson_options(options):
    field = "extra_meson_options"
    if not isinstance(options, dict):
        return [f"{field}: must be a key/value map; omit the field if unused"]
    errors = []
    for key, value in options.items():
        if not isinstance(key, str) or not MESON_KEY_RE.fullmatch(key):
            errors.append(f"{field}: {key!r} is not a valid Meson option name")
        elif key in RESERVED_MESON_OPTIONS:
            errors.append(f"{field}: '{key}' is not allowed; {RESERVED_MESON_OPTIONS[key]}")
        elif not isinstance(value, (str, int)):  # bool is a subclass of int
            errors.append(f"{field}: '{key}' must be a string, integer or boolean")
        elif isinstance(value, str) and UNSAFE_VALUE_RE.search(value):
            errors.append(
                f"{field}: '{key}' must not contain quotes, backslashes, '$', backticks "
                "or control characters"
            )
        elif isinstance(value, str) and MACHINE_FLAG_RE.search(value):
            errors.append(
                f"{field}: '{key}' must not contain 'native' or -march/-mcpu/-mtune; "
                "use the cpu_instruction_set field"
            )
    return errors


def check_matrix(spec, matrix):
    """Check a schema-valid spec against the compatibility matrix."""
    errors = []

    dpdk = spec["dpdk_version"]
    series = next((s for s in matrix["dpdk"].values() if dpdk in s["releases"]), None)
    if series is None:
        supported = [r for s in matrix["dpdk"].values() for r in s["releases"]]
        errors.append(f"dpdk_version: '{dpdk}' is not supported (supported: {join(supported)})")
    elif "ipsec_mb_version" in spec and spec["ipsec_mb_version"] not in series["ipsec_mb"]:
        errors.append(
            f"ipsec_mb_version: '{spec['ipsec_mb_version']}' is not supported with DPDK "
            f"{dpdk} (supported: {join(series['ipsec_mb'])})"
        )

    base_os = spec["base_os"]
    if base_os not in matrix["base_os"]:
        errors.append(
            f"base_os: '{base_os}' is not supported (supported: {join(matrix['base_os'])})"
        )
    else:
        name, version = resolve_compiler(spec, matrix)
        available = matrix["base_os"][base_os][name]["versions"]
        isa = spec["cpu_instruction_set"]
        minimum = matrix["cpu_instruction_set"][isa][name]
        if version not in available:
            errors.append(
                f"compiler: {name} {version} is not available on {base_os} "
                f"(available: {join(available)})"
            )
        elif version < minimum:
            usable = [v for v in available if v >= minimum]
            fix = f"available on {base_os}: {join(usable)}" if usable else f"none on {base_os}"
            errors.append(
                f"compiler: {isa} needs {name} {minimum} or newer, but this spec uses "
                f"{name} {version} ({fix})"
            )

    for tool in spec.get("extra_tools", []):
        if tool not in matrix["extra_tools"]:
            errors.append(
                f"extra_tools: '{tool}' is not supported "
                f"(supported: {join(matrix['extra_tools'])})"
            )
    return errors


def validate_spec(spec, matrix):
    """Return a list of error messages; empty if the spec is valid."""
    return check_schema(spec) or check_matrix(spec, matrix)


def main():
    parser = argparse.ArgumentParser(description="Validate DPDK image build specs.")
    parser.add_argument("specs", nargs="+", metavar="SPEC", help="build spec YAML file")
    parser.add_argument("--matrix", default=DEFAULT_MATRIX, help="compatibility matrix file")
    args = parser.parse_args()

    try:
        matrix = load_matrix(args.matrix)
    except LoadError as e:
        print(f"ERROR {args.matrix}: {e}", file=sys.stderr)
        return 1

    failed = False
    images = {}
    for path in args.specs:
        try:
            spec = load_yaml(path)
            errors = validate_spec(spec, matrix)
        except LoadError as e:
            errors = [str(e)]
        if not errors:
            image = f"{spec['image_name']}:{resolve_tag(spec, matrix)}"
            if image in images:
                errors = [f"tag: {image} is also produced by {images[image]}; set a unique tag"]
            else:
                images[image] = path
                print(f"OK {path}: {image}")
        for error in errors:
            failed = True
            print(f"ERROR {path}: {error}", file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
