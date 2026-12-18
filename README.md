# labapi

A high-level Python interface to LabArchives notebooks.

[![Python Version](https://img.shields.io/badge/python-3.11+-blue.svg)](https://www.python.org/downloads/)
[![Tests](https://github.com/nimh-dsst/labapi/actions/workflows/unit_tests.yml/badge.svg?branch=main)](https://github.com/nimh-dsst/labapi/actions/workflows/unit_tests.yml)
[![DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.19599400.svg)](https://doi.org/10.5281/zenodo.19599400)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/license/MIT)

`labapi` represents LabArchives notebooks, folders, pages, and entries as
Python objects. You can navigate by path, work with attachments, search
notebook entries, and get or create pages and folders by path.

The library handles authentication, request signing, XML response parsing,
search-result pagination, and entry-type decoding.

[Source](https://github.com/nimh-dsst/labapi) | [Docs](https://nimh-dsst.github.io/labapi/) | [Issues](https://github.com/nimh-dsst/labapi/issues)

## Start Here

- If you are new to `labapi`, follow the [First Success Tutorial](https://nimh-dsst.github.io/labapi/latest/quick_start/tutorial.html).
- If you already use `labapi`, go to the [Quick Start](https://nimh-dsst.github.io/labapi/latest/quick_start/index.html), [User Guide](https://nimh-dsst.github.io/labapi/latest/guide/index.html), [Examples](https://nimh-dsst.github.io/labapi/latest/examples/index.html), or [FAQ](https://nimh-dsst.github.io/labapi/latest/faq.html).
- To work on the package itself, start with [CONTRIBUTING.md](https://github.com/nimh-dsst/labapi/blob/main/CONTRIBUTING.md).

## Install

Requirements:

- Python 3.11.5+
- `uv` (recommended) or `pip`

Recommended install for local use:

```bash
uv add "labapi[dotenv,builtin-auth]"
# or
pip install "labapi[dotenv,builtin-auth]"
```

Other install options:

```bash
# Minimal install
uv add labapi
# or
pip install labapi

# Minimal install plus .env loading
uv add "labapi[dotenv]"
# or
pip install "labapi[dotenv]"
```

Extras:

- `dotenv` loads `LABAPI_API_URL`, `LABAPI_ACCESS_KEYID`, and `LABAPI_ACCESS_PWD` from a local `.env` file.
- `builtin-auth` enables `default_authenticate()` to open the LabArchives login flow in a local browser.
- `export` lets `Notebook.export()` read native LabArchives backup archives.
- `truststore` lets `Client(ssl_host_bundle=True)` verify TLS certificates against the operating system's trust store.

## Configure Credentials

LabArchives issues API keys on request. Ask your institution's LabArchives site administrator or Enterprise Success Team contact to request API access, or contact [support@labarchives.com](mailto:support@labarchives.com). LabArchives provides the Access Key ID, Access Password, and the API base URL for your region.

Add your LabArchives API credentials to a `.env` file:

```env
LABAPI_API_URL=https://api.labarchives.com
LABAPI_ACCESS_KEYID=your_access_key_id
LABAPI_ACCESS_PWD=your_access_password
```

Or set them directly in your shell:

```bash
export LABAPI_API_URL=https://api.labarchives.com
export LABAPI_ACCESS_KEYID=your_access_key_id
export LABAPI_ACCESS_PWD=your_access_password
```

```powershell
$env:LABAPI_API_URL="https://api.labarchives.com"
$env:LABAPI_ACCESS_KEYID="your_access_key_id"
$env:LABAPI_ACCESS_PWD="your_access_password"
```

The unprefixed names (`API_URL`, `ACCESS_KEYID`, `ACCESS_PWD`) and `LA_AUTH_BROWSER` still work but are deprecated and emit a `DeprecationWarning`.

## Quick Start

```python
from datetime import datetime

from labapi import Client, NotebookPage, TextEntry

with Client() as client:
    user = client.default_authenticate()

    notebook_name = next(iter(user.notebooks))
    notebook = user.notebooks[notebook_name]
    page = notebook.create(
        NotebookPage,
        f"API tutorial - {datetime.now():%Y-%m-%d %H:%M:%S}",
    )
    page.entries.create(TextEntry, "<p>Hello from labapi!</p>")
```

## Common Tasks

Authenticate in a service or callback-based app:

```python
from labapi import Client

with Client() as client:
    auth_url = client.generate_auth_url(callback_url)
    # Redirect the user to auth_url, then read email + auth_code
    user = client.login(email, auth_code)
```

Create different entry types:

```python
from labapi import HeaderEntry, PlainTextEntry, TextEntry

page.entries.create(TextEntry, "<p>Rich text content</p>")
page.entries.create(HeaderEntry, "Final Conclusions")
page.entries.create(PlainTextEntry, "<p>Literal text</p>")
page.entries.create_json_entry({"yield": 0.85, "purity": "99%"})
```

Browse notebooks by name and path:

```python
for name in user.notebooks:
    print(name)

notebook = user.notebooks["My Research Notebook"]
page = notebook.traverse("Experiments/2026/Results")
```

## Documentation Map

- [First Success Tutorial](https://nimh-dsst.github.io/labapi/latest/quick_start/tutorial.html): install, authenticate, and create a first entry.
- [Quick Start](https://nimh-dsst.github.io/labapi/latest/quick_start/index.html): setup, navigation, page creation, uploads, and basic write operations.
- [Authentication Guide](https://nimh-dsst.github.io/labapi/latest/guide/auth.html): browser authentication, terminal/manual authentication, and callback URL authentication.
- [User Guide](https://nimh-dsst.github.io/labapi/latest/guide/index.html): paths, entries, API behavior, exceptions, limits, and architecture notes.
- [Examples](https://nimh-dsst.github.io/labapi/latest/examples/index.html): scripts for JSON sync, folder export, and CSV table updates.
- [FAQ](https://nimh-dsst.github.io/labapi/latest/faq.html): authentication, certificate, and environment troubleshooting.

## Development

Clone the repo and install development dependencies:

```bash
git clone https://github.com/nimh-dsst/labapi.git
cd labapi
uv sync --all-groups
pre-commit install --hook-type pre-commit --hook-type pre-push
```

Common checks:

```bash
uv run pytest
uv run ruff check --fix .
uv run ruff format .
uv run pyright
```

Integration tests are opt-in and require live credentials. See [CONTRIBUTING.md](https://github.com/nimh-dsst/labapi/blob/main/CONTRIBUTING.md) for the full setup, including `AUTH_EMAIL` and `AUTH_KEY`.

## AI Usage Disclosure

The authors designed `labapi`'s foundational architecture and implemented its core. Generative AI subsequently assisted with development, testing, maintenance, release work, and project documentation. The authors retain final control over the library's scope, behavior, and public interface and take responsibility for the software, reviewing and accepting AI-assisted changes through public pull requests. The tools used were Anthropic's Claude (Opus 4.6, Opus 4.8, Opus 5, Opus 5.5, Sonnet 4.6, Sonnet 5, Fable 5, Fable 5.1, and Fable 5.2) and OpenAI's Codex (GPT-5.4, GPT-5.5, and GPT-5.6 Luna, Sol, and Terra).

## License

This project is licensed under the MIT License. See the [LICENSE](https://github.com/nimh-dsst/labapi/blob/main/LICENSE) file for details.
