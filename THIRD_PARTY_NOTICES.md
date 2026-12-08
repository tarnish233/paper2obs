# Third-party notices

paper2obs is licensed under the GNU Affero General Public License, version 3
(AGPL-3.0-only); see `LICENSE`. This file records the third-party components in the
standalone macOS release, their licenses, and where their corresponding sources are.

## PDF engine and Python packages

| Component | Version | License | License text in release | Corresponding source |
|---|---:|---|---|---|
| PyMuPDF | 1.28.2 | AGPL-3.0-only or commercial (Artifex) | `LICENSE`, `THIRD_PARTY_LICENSES/pymupdf/COPYING` | [PyMuPDF 1.28.2 sdist](https://files.pythonhosted.org/packages/a3/fb/b6761fa2d5266f2cdb24c3b91f4023070ab7848381417678e7a289a1d52a/pymupdf-1.28.2.tar.gz), SHA-256 `5e0be7908a715aa20333caddd73f1d6f01e4cd0c26e869fa2dd0b7f344da2249` |
| MuPDF (libmupdf) | 1.28.2 | AGPL-3.0-only or commercial (Artifex) | `LICENSE`, `THIRD_PARTY_LICENSES/mupdf/COPYING` | [MuPDF 1.28.2 source](https://mupdf.com/downloads/archive/mupdf-1.28.2-source.tar.gz) |
| PyMuPDF4LLM | 0.3.4 | AGPL-3.0-only or commercial (Artifex) | `THIRD_PARTY_LICENSES/pymupdf4llm/LICENSE` | [PyMuPDF4LLM 0.3.4 sdist](https://files.pythonhosted.org/packages/a6/9b/97c4fad642f0147af3e884126d80635a1fae02c836fde9c22f0efc053254/pymupdf4llm-0.3.4.tar.gz), SHA-256 `48d396a5fb3c14351493c7f1dd25b2a843efdbdc4526e489ee100643a2cebec1` |
| beautifulsoup4 / soupsieve | 4.15.0 / 4.1.4 | MIT | `app/_internal/*.dist-info/licenses/` | [beautifulsoup4](https://pypi.org/project/beautifulsoup4/4.15.0/), [soupsieve](https://pypi.org/project/soupsieve/4.1.4/) |
| markdownify | 1.2.4 | MIT | `app/_internal/*.dist-info/licenses/` | [markdownify 1.2.4](https://pypi.org/project/markdownify/1.2.4/) |
| markdown-it-py / mdit-py-plugins / mdurl | 4.3.0 / 0.7.0 / 0.1.2 | MIT | `app/_internal/*.dist-info/licenses/` | [markdown-it-py](https://pypi.org/project/markdown-it-py/4.3.0/), [mdit-py-plugins](https://pypi.org/project/mdit-py-plugins/0.7.0/), [mdurl](https://pypi.org/project/mdurl/0.1.2/) |
| tabulate | 0.10.0 | MIT | `app/_internal/*.dist-info/licenses/` | [tabulate 0.10.0](https://pypi.org/project/tabulate/0.10.0/) |
| typing_extensions | 4.16.0 | PSF-2.0 | `app/_internal/*.dist-info/licenses/` | [typing_extensions 4.16.0](https://pypi.org/project/typing-extensions/4.16.0/) |
| certifi | 2026.11.20 | MPL-2.0 | `app/_internal/*.dist-info/licenses/` | [certifi 2026.11.20](https://pypi.org/project/certifi/2026.11.20/) |

The standalone build bundles Python **3.13.13** (PSF-2.0) and the following native
libraries from conda-forge. The release environment is specified in the source
repository's `packaging/macos/environment.yml`.
`THIRD_PARTY_LICENSES/` contains the license files that conda-forge shipped
with those packages.

| Native component | Version | License | Source archive (conda-forge recipe) |
|---|---:|---|---|
| Python | 3.13.13 | PSF-2.0 | https://www.python.org/ftp/python/3.13.13/Python-3.13.13.tar.xz |
| OpenSSL | 3.6.5 | Apache-2.0 | https://github.com/openssl/openssl/releases/download/openssl-3.6.5/openssl-3.6.5.tar.gz |
| libffi | 3.5.2 | MIT | https://github.com/libffi/libffi/releases/download/v3.5.2/libffi-3.5.2.tar.gz |
| libexpat | 2.8.1 | MIT | https://github.com/libexpat/libexpat/releases/download/R_2_8_1/expat-2.8.1.tar.xz |
| liblzma / xz | 5.8.3 | 0BSD | https://github.com/tukaani-project/xz/releases/download/v5.8.3/xz-5.8.3.tar.gz |
| libmpdec | 4.0.0 | BSD-2-Clause | https://www.bytereef.org/software/mpdecimal/releases/mpdecimal-4.0.0.tar.gz |
| zlib | 1.3.2 | Zlib | https://gnupg.org/ftp/gcrypt/zlib/zlib-1.3.2.tar.gz |
| bzip2 | 1.0.8 | bzip2-1.0.6 | https://gitlab.com/bzip2/bzip2/-/archive/bzip2-1.0.8/bzip2-bzip2-1.0.8.tar.gz |

`PyInstaller` is used only to assemble the release and is not included in the
published runtime. The complete paper2obs source for each release is the matching
Git tag in https://github.com/tarnish233/paper2obs.
