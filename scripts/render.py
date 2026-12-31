#!/usr/bin/env python3
"""Render a build spec into build/<spec name>.Dockerfile.

Usage: render.py SPEC

The spec is validated first. Requires PyYAML and Jinja2.
"""

import argparse
import json
import shlex
import sys
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, StrictUndefined

import validate

ROOT = Path(__file__).resolve().parent.parent
LABEL_PREFIX = "io.github.sknrao.dpdk-images."
IPSEC_MB_DRIVER = "crypto/ipsec_mb"


def compiler_setup(spec, matrix):
    """Return (packages, CC value, directory to add to PATH or None)."""
    name, version = validate.resolve_compiler(spec, matrix)
    distro = matrix["base_os"][spec["base_os"]]
    if distro["package_manager"] == "apt":
        return [f"{name}-{version}"], f"{name}-{version}", None
    if version == distro[name]["default"]:
        return [name], name, None
    toolset = f"gcc-toolset-{version}"
    return [f"{toolset}-gcc", f"{toolset}-binutils"], "gcc", f"/opt/rh/{toolset}/root/usr/bin"


def meson_command(spec, cc):
    """Return the full configure command, quoted for the shell."""
    options = {
        "prefix": "/usr/local",
        "libdir": "lib",
        # Link the apps to the shared libraries instead of embedding a copy in each.
        "default_library": "shared",
        "cpu_instruction_set": spec["cpu_instruction_set"],
    }
    for field in ("enable_drivers", "disable_drivers"):
        if spec.get(field):
            options[field] = ",".join(spec[field])
    for key, value in spec.get("extra_meson_options", {}).items():
        options[key] = str(value).lower() if isinstance(value, bool) else str(value)
    args = [shlex.quote(f"-D{key}={value}") for key, value in options.items()]
    return " ".join([f"CC={cc}", "meson", "setup", "build", *args])


def build_info(spec, matrix, meson):
    """Every spec field, with compiler version and tag resolved, plus the Meson command."""
    info = {field: spec.get(field) for field in validate.REQUIRED + validate.OPTIONAL}
    info["compiler"] = "{}-{}".format(*validate.resolve_compiler(spec, matrix))
    info["tag"] = validate.resolve_tag(spec, matrix)
    info["meson_configure"] = meson
    return info


def build_labels(info):
    labels = {
        "org.opencontainers.image.title": info["image_name"],
        "org.opencontainers.image.version": info["tag"],
        "org.opencontainers.image.base.name": info["base_os"],
        "org.opencontainers.image.source": "https://github.com/sknrao/dpdk-images",
    }
    for key, value in info.items():
        if value is None:
            value = ""
        elif not isinstance(value, str):
            value = json.dumps(value, ensure_ascii=False)
        labels[LABEL_PREFIX + key.replace("_", "-")] = value
    return labels


def render(spec, matrix):
    """Return Dockerfile text for a valid spec."""
    distro = matrix["base_os"][spec["base_os"]]
    dpdk = spec["dpdk_version"]
    series = next(s for s in matrix["dpdk"].values() if dpdk in s["releases"])
    ipsec_mb = spec.get("ipsec_mb_version")
    ipsec_mb_cmake = ipsec_mb is not None and int(ipsec_mb.split(".")[0]) >= 3

    compiler_packages, cc, compiler_path = compiler_setup(spec, matrix)
    # libarchive is left out: it is optional and pulls large libraries into the image.
    deps = series["required_deps"] + ["libelf", "xz"]
    if ipsec_mb:
        deps += ["nasm"] + (["cmake", "perl"] if ipsec_mb_cmake else [])
    packages = [p for d in deps for p in distro["packages"][d]] + compiler_packages

    info = build_info(spec, matrix, meson_command(spec, cc))
    env = Environment(
        loader=FileSystemLoader(ROOT / "templates"),
        undefined=StrictUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
        keep_trailing_newline=True,
    )
    # A JSON string is also a valid double-quoted Dockerfile string: the validator
    # rejects '$' and control characters.
    env.filters["quoted"] = lambda s: json.dumps(s, ensure_ascii=False)
    return env.get_template("Dockerfile.j2").render(
        base_os=spec["base_os"],
        package_manager=distro["package_manager"],
        extra_repos=distro.get("extra_repos", []),
        build_packages=list(dict.fromkeys(packages)),
        tool_packages=[p for t in spec.get("extra_tools", []) for p in distro["tools"][t]],
        cc=cc,
        compiler_path=compiler_path,
        dpdk_version=dpdk,
        dpdk_sha256=series["releases"][dpdk],
        ipsec_mb_version=ipsec_mb,
        ipsec_mb_sha256=matrix["ipsec_mb_sha256"][ipsec_mb] if ipsec_mb else None,
        ipsec_mb_cmake=ipsec_mb_cmake,
        expect_ipsec_mb_driver=ipsec_mb is not None
        and validate.driver_enabled(spec, IPSEC_MB_DRIVER),
        meson_configure=info["meson_configure"],
        labels=build_labels(info),
        build_info=json.dumps(info, indent=2, ensure_ascii=False),
    )


def main():
    parser = argparse.ArgumentParser(description="Render a build spec into a Dockerfile.")
    parser.add_argument("spec", metavar="SPEC", type=Path, help="build spec YAML file")
    args = parser.parse_args()

    try:
        matrix = validate.load_matrix(validate.DEFAULT_MATRIX)
        spec = validate.load_yaml(args.spec)
    except validate.LoadError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1
    errors = validate.validate_spec(spec, matrix)
    for error in errors:
        print(f"ERROR {args.spec}: {error}", file=sys.stderr)
    if errors:
        return 1

    output = ROOT / "build" / f"{args.spec.stem}.Dockerfile"
    output.parent.mkdir(exist_ok=True)
    output.write_text(render(spec, matrix), encoding="utf-8", newline="\n")
    print(f"Wrote {output} for {spec['image_name']}:{validate.resolve_tag(spec, matrix)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
