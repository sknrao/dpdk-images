# dpdk-images

Build custom DPDK container images from YAML build specs and publish them to Docker Hub.

## Repository Structure

- `builds/` — One YAML build spec per image
- `templates/Dockerfile.j2` — Jinja2 Dockerfile template
- `scripts/render.py` — Renders a build spec into a Dockerfile
- `scripts/validate.py` — Checks build specs against the schema and `compat-matrix.yaml`
- `scripts/smoke-test.sh` — Runs inside the built image
- `compat-matrix.yaml` — Supported version combinations
- `.github/workflows/build.yml` — CI/CD workflow for building and publishing images
- `AGENTS.md` — Instructions for AI agents working in this repository

## Build Spec

Each file in `builds/` describes one image. See [`builds/example.yaml`](builds/example.yaml) for a spec that uses every field. A minimal spec:

```yaml
base_os: ubuntu:24.04
dpdk_version: "26.11"
compiler: gcc
cpu_instruction_set: znver4
image_name: dpdk
```

| Field | Required | Description |
| --- | --- | --- |
| `base_os` | yes | Base image, e.g. `ubuntu:24.04`, `rockylinux:9`, `debian:12` |
| `dpdk_version` | yes | DPDK release tarball version from [fast.dpdk.org](https://fast.dpdk.org/rel/), e.g. `"26.11"` |
| `compiler` | yes | `gcc` or `clang`, optionally with a major version, e.g. `gcc-13`. Without one, the distro default is used |
| `cpu_instruction_set` | yes | `generic`, `znver3`, `znver4` or `znver5`. `native` is never allowed, because the image would depend on the build machine |
| `image_name` | yes | Docker Hub repository, as `name` or `namespace/name`, without a tag |
| `enable_drivers` | no | List for Meson `-Denable_drivers`, as `class/name`; `*` wildcards work, e.g. `net/*`. If omitted, all drivers whose dependencies are met are built |
| `disable_drivers` | no | List for Meson `-Ddisable_drivers`, in the same format |
| `extra_meson_options` | no | Map of other Meson options to string, integer or boolean values |
| `ipsec_mb_version` | no | If set, build this [intel-ipsec-mb](https://github.com/intel/intel-ipsec-mb/releases) release from source. Use the tag without the `v`, e.g. `"1.5"` or `"3.0.0"` |
| `extra_tools` | no | List of tools to install: `perf`, `gdb`, `strace`, `tcpdump`, `iproute2`, `pciutils` |
| `tag` | no | Image tag. If omitted, it is derived (see below) |

Unknown fields and duplicate keys are errors. Also note:

- **Quote version numbers.** Unquoted, YAML reads `25.10` as the number `25.1`, so numeric values are rejected.
- **The instruction set has one source.** `extra_meson_options` rejects `cpu_instruction_set`, `machine`, `platform`, `enable_drivers` and `disable_drivers`, and any value containing `native`, `-march`, `-mcpu` or `-mtune`.

### Derived tags

The derived tag is `<dpdk_version>-<os><os version>-<compiler><major version>-<cpu_instruction_set>`, e.g. `26.11-ubuntu24.04-gcc13-znver4`. It does not include drivers, Meson options, ipsec-mb or tools, so set `tag` explicitly when specs differ only in those.

### Validation

`scripts/validate.py` needs Python 3 and PyYAML (`pip install pyyaml`):

```sh
python scripts/validate.py builds/example.yaml
```

It checks the schema, then the versions in [`compat-matrix.yaml`](compat-matrix.yaml): DPDK releases, ipsec-mb versions per DPDK series, compiler versions per OS, minimum compiler versions per instruction set, and tools. It prints every error found and exits non-zero if there are any. Pass several specs at once to also catch two that produce the same image and tag.

To support a new version, add it to `compat-matrix.yaml`.
