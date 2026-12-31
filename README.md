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
| `image_name` | yes | Docker Hub repository name, e.g. `dpdk`, without a namespace or tag. CI adds the `DOCKERHUB_USERNAME` namespace |
| `enable_drivers` | no | List for Meson `-Denable_drivers`, as `class/name`; `*` wildcards work, e.g. `net/*`. If omitted, all drivers whose dependencies are met are built. If set, it must include `net/null`, which the smoke test uses |
| `disable_drivers` | no | List for Meson `-Ddisable_drivers`, in the same format |
| `extra_meson_options` | no | Map of other Meson options to string, integer or boolean values |
| `ipsec_mb_version` | no | If set, build this [intel-ipsec-mb](https://github.com/intel/intel-ipsec-mb/releases) release from source. Use the tag without the `v`, e.g. `"1.5"` or `"3.0.0"` |
| `extra_tools` | no | List of tools to install: `perf`, `gdb`, `strace`, `tcpdump`, `iproute2`, `pciutils` |
| `tag` | no | Image tag. If omitted, it is derived (see below) |

Unknown fields and duplicate keys are errors. Also note:

- **Quote version numbers.** Unquoted, YAML reads `25.10` as the number `25.1`, so numeric values are rejected.
- **The instruction set has one source.** `extra_meson_options` rejects `cpu_instruction_set`, `machine`, `platform`, `enable_drivers` and `disable_drivers`, the install paths `prefix`, `libdir` and `bindir`, and any value containing `native`, `-march`, `-mcpu` or `-mtune`.

### Derived tags

The derived tag is `<dpdk_version>-<os><os version>-<compiler><major version>-<cpu_instruction_set>`, e.g. `26.11-ubuntu24.04-gcc13-znver4`. It does not include drivers, Meson options, ipsec-mb or tools, so set `tag` explicitly when specs differ only in those.

### Validation

`scripts/validate.py` needs Python 3 and PyYAML (`pip install pyyaml`):

```sh
python scripts/validate.py builds/example.yaml
```

It checks the schema, then the versions in [`compat-matrix.yaml`](compat-matrix.yaml): DPDK releases, ipsec-mb versions per DPDK series, compiler versions per OS, minimum compiler versions per instruction set, and tools. It prints every error found and exits non-zero if there are any. Pass several specs at once to also catch two that produce the same image and tag.

To support a new version, add it to `compat-matrix.yaml`, including the tarball's SHA-256.

## Building an Image

`scripts/render.py` also needs Jinja2 (`pip install pyyaml jinja2`). It validates the spec and writes `build/<spec name>.Dockerfile`, which needs Docker with BuildKit:

```sh
python scripts/render.py builds/example.yaml
docker build -f build/example.Dockerfile -t dpdk:26.11-example build
```

The runtime image contains the DPDK apps and shared libraries, the libraries they need, and `extra_tools`. To keep it small, it leaves out:

- headers, static libraries and pkg-config files, so it cannot be used to compile applications
- the `dpdk-*.py` tools, such as `dpdk-devbind.py`, because they need Python
- libarchive support, which DPDK treats as optional

Every spec field and the full `meson setup` command are recorded in `/etc/dpdk-build-info.json` and in image labels starting with `io.github.sknrao.dpdk-images.`. The compiler version and tag are recorded as resolved, and unset fields are `null` in the file and empty in the labels.

### Smoke test

`scripts/smoke-test.sh` runs inside the image and needs no hugepages, NICs or extra privileges:

```sh
docker run --rm -v "$PWD/scripts:/scripts:ro" dpdk:26.11-example sh /scripts/smoke-test.sh
```

It checks the DPDK version, forwards packets between two null ports with `dpdk-testpmd`, and checks that `enable_drivers` and `extra_tools` are present. The CPU must support the image's `cpu_instruction_set`; otherwise the test fails and says so.

## Continuous Integration

`.github/workflows/build.yml` validates, renders, builds and smoke-tests each spec, as follows:

| Trigger | Specs built | Pushed to Docker Hub |
| --- | --- | --- |
| Pull request that changes `builds/**` | Those added or changed | No |
| Push to `main` that changes `builds/**` | Those added or changed | Yes |
| Manual run | The `spec` input | Only when run on `main` |

Images are pushed as `<DOCKERHUB_USERNAME>/<image_name>:<tag>`, and only if the smoke test passes. An existing tag is overwritten. The workflow needs the repository secrets `DOCKERHUB_USERNAME` and `DOCKERHUB_TOKEN`.

GitHub-hosted runners do not guarantee a CPU model, so the smoke test, and with it the push, can fail for `znver4` and `znver5` images.
