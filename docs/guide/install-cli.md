# Install the command line

Status: current.

If you manage many agent definitions, apply the same change to staging and production, or let a pipeline publish after a review, the Ops AI command line lets you script your team's agents, workflows, knowledge, apps and tasks from a terminal and keep them in version control. The console is the place to look at a run.

The `opsai` command line works against an Ops AI install that someone else runs. It installs on its own, without the
platform. It needs only Python 3.11 or newer (tested on 3.11 to 3.13) and three small packages, so you can also install
it through a company package mirror, or with no network at all. The steps below install it, sign you in and check that
it works.

## Install

You install the package from a clone or from the wheel your operator gives you.

From a clone of the repository, with uv:

```bash
uv tool install ./sdk/python
opsai --help                             # prints "usage: opsai ..." and the areas
```

With pip, give `python -m pip install --user` the same folder.

From a wheel your operator built. They make it in a clone:

```bash
uv build --out-dir dist sdk/python       # in the clone: writes ops_ai-<version>-py3-none-any.whl to dist/
```

On your machine, in the folder that holds only that file:

```bash
uv tool install ./ops_ai-*.whl           # or: python -m pip install --user ./ops_ai-*.whl
```

Install `ops-ai` from the clone or from a built file, and never by its name until this page says so. The name alone is
right only with a company index or a folder of wheels that holds the package.

To check and test [plugins](plugins.md) with `opsai plugin`, install the plugin library too (tested on Python 3.11 to
3.13, and it refuses newer ones). Name both files, with uv and with pip:

```bash
uv build --out-dir dist packages/ops_plugin_sdk                     # in the clone, beside the first build
uv tool install ./ops_ai-*.whl --with ./ops_plugin_sdk-*.whl        # on your machine
python -m pip install --user ./ops_ai-*.whl ./ops_plugin_sdk-*.whl  # the same with pip
```

The package is `ops-ai` and the command is `opsai`. The package also installs an `ops` command for one release, which
only prints a message that `opsai` is the new name.

If your shell cannot find `opsai` after the install, its folder is not on your PATH. Run `uv tool update-shell` and open
a new shell, or add `~/.local/bin` (where pip installs on Linux and macOS) to your PATH.

## Sign in

```bash
opsai login --base-url https://ops.example.com --email you@example.com
opsai people me
```

`opsai login` asks for your password and saves the address, your team and the session in a profile, which every later
command and the Python client read. The session renews itself, and no token is ever printed. Several programs can use the
same profile at once.

```bash
opsai logout
```

`opsai logout` ends the sign-in of the current profile, or of `--profile NAME`, on the server and removes its tokens. The
profile keeps its address and team. While `OPS_TOKEN` or `OPS_API_KEY` is set, later commands still use it, and
`opsai logout` says so. Sharing a saved sign-in was not tried on Windows.

| Setting | What it does | Default |
|---|---|---|
| `--profile NAME` or `OPS_PROFILE` | Keeps several sign-ins side by side, such as staging and production | `default` |
| `OPS_BASE_URL` | The Ops AI address, when no profile holds one | none |
| `OPS_CONFIG` | Reads profiles from another file | the profile file in your home folder |
| `--team ID` | Acts in another of your teams | the team saved at sign-in |
| `--json` | Prints JSON instead of a table, on every command | off |

## Through a company mirror

Point uv or pip at your mirror's Python index. For Sonatype Nexus the index is
`https://<nexus-host>/repository/<repo-name>/simple/`, so include the trailing `/simple/`.

| Setting | For | Notes |
|---|---|---|
| `UV_DEFAULT_INDEX` (or `UV_INDEX_URL`) | uv | Replaces the public index |
| `PIP_INDEX_URL` | pip | `PIP_EXTRA_INDEX_URL` adds a second index |
| `SSL_CERT_FILE` (also `PIP_CERT`) | A company CA certificate, as a PEM file | `UV_NATIVE_TLS=1` makes uv use the operating system's certificates instead |
| `PIP_TRUSTED_HOST` / `UV_INSECURE_HOST` | A host without valid TLS | Prefer a CA certificate |

```bash
export UV_DEFAULT_INDEX=https://nexus.example.com/repository/pypi-group/simple/
export SSL_CERT_FILE=/etc/ssl/company-ca.pem
uv tool install ./sdk/python
```

Keep credentials out of URLs in shared files, because a URL with a password shows up in logs and shell history. Use a
`~/.netrc` file (`machine nexus.example.com login <user> password <token>`, mode 600), which uv and pip both read, or
uv's `UV_INDEX_<NAME>_USERNAME` and `UV_INDEX_<NAME>_PASSWORD` with a named index.

If a firewall policy on the mirror blocks packages, allow the ones below, which the command line needs, at any version in range:

| Package | Versions accepted | Newest tested |
|---|---|---|
| httpx | 0.27 up to, not including, 1.0 | 0.28.1 |
| typing-extensions | 4.12 or newer | 4.16.0 |
| pyyaml | 6.0 or newer | 6.0.3 |
| httpcore | any that httpx accepts (1.x) | 1.0.9 |
| h11 | any that httpcore accepts | 0.16.0 |
| anyio | any that httpx accepts (4.x) | 4.16.0 |
| idna | any that anyio and httpx accept | 3.20 |
| certifi | any | 2026.10.23 |

Installing from a clone also builds the package, which needs `hatchling`, `packaging`, `pathspec`, `pluggy`, `tomlkit`
and `trove-classifiers` from the mirror. Installing a built wheel needs none of them.

## With no network

On a machine with internet, put the wheel and its dependencies in one folder:

```bash
python -m pip wheel --no-deps --wheel-dir wheelhouse ./sdk/python
python -m pip download --dest wheelhouse httpx pyyaml typing-extensions
```

Copy the folder to the target machine and install from it alone:

```bash
uv tool install --no-index --find-links wheelhouse ops-ai     # or: python -m pip install --user --no-index --find-links wheelhouse ops-ai
opsai --help
```

The `pyyaml` file fits one operating system and Python version, so run these lines on a machine like the target. To build
one folder for macOS, Linux and Windows with Python 3.11 to 3.14, run this in a clone and copy `dist/wheelhouse`:

```bash
make wheelhouse
```

You can upload the same folder to a hosted repository in your company index, with `twine upload` for example.

## Expected result

`opsai --help` prints the areas, and `opsai people me` prints you and your team. From then on a definition is a file:
validate it, apply it, and review the change in your repository like any other.

## Next

<!-- site: cards -->
- **[Quickstart](quickstart.md)**: Build and run a first workflow with the command line.
- **[Build an agent](use-cases/build-an-agent.md)**: Write, test and publish an agent from a file.
- **[Agents](agents.md)**: See the agent commands.
- **[Workflows](workflows.md)**: See the workflow commands.
