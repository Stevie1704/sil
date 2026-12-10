# Contributing

## The terms a contribution is accepted under

SiL is licensed under the Apache License 2.0. Contributions come in under the
same license.

This is Section 5 of the license itself:

> Unless You explicitly state otherwise, any Contribution intentionally
> submitted for inclusion in the Work by You to the Licensor shall be under the
> terms and conditions of this License, without any additional terms or
> conditions.

So:

- You keep the copyright in what you write. Nothing is assigned to anyone.
- You license your contribution under Apache-2.0, including its patent grant,
  to the project and to everyone who receives the project.
- There is no separate contributor license agreement to sign.

When you open a pull request you confirm that you wrote the contribution, or
that you have the right to submit it under Apache-2.0. If your employer holds
rights in your work, get their permission before you submit.

Do not paste code you found elsewhere unless its license permits redistribution
under Apache-2.0. Name the source and its license in the pull request when you
do. A new third-party dependency must be permissive and must be added to
[THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md) in the same pull request.

That permissive requirement is about what SiL ships. A third-party artifact
that a proof under [proofs/](proofs/) downloads to run against a release is
not a dependency: no copy of it is in this repository, nothing here links
against it, and none of it reaches a published SiL artifact. Such an artifact
may carry any license that permits the use the proof makes of it, and is
recorded in its own section of THIRD-PARTY-NOTICES.md rather than in the
permissive inventory. Name it and its license in the pull request as above.

Do not add a per-file copyright header. The root [LICENSE](LICENSE) and
[NOTICE](NOTICE) cover the whole repository.

## Before you write code

Work starts from a [GitHub issue](https://github.com/Stevie1704/sil/issues).
The issue states what to build and the acceptance criteria that decide when it
is done. Open one and agree on the shape before you write the change; that is
cheaper than rewriting the pull request.

Read [GLOSSARY.md](GLOSSARY.md) for the vocabulary and [DESIGN.md](DESIGN.md) for
the decisions already taken. Use the terms as `GLOSSARY.md` defines them.
[SUPPORT.md](SUPPORT.md) says which interfaces are compatibility surfaces; a
change to one of them belongs in the pull request description.

## Before you open a pull request

Build and run the full suite. The kernel build needs OpenSSL 3.0 or newer with
its static library (`libssl-dev` on Debian and Ubuntu, `openssl@3` from Homebrew
on a macOS development host):

```sh
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release && cmake --build build -j "$(getconf _NPROCESSORS_ONLN)"
ctest --test-dir build --output-on-failure
uv venv .venv && uv pip install -p .venv/bin/python --constraint python/requirements-dev.lock -e "python/[dev]"
.venv/bin/python -m pytest tests/
```

`python/requirements-dev.lock` fixes the dev dependency versions that `make
venv` and the gating CI jobs install. The `latest` leg of the CI
`python-versions` job installs without it, so a new upstream release shows
there first. After a change to the `dev` extra, or to update the versions,
make the lock again and commit it:

```sh
uv pip compile --upgrade python/pyproject.toml --extra dev --universal --python-version 3.11 -o python/requirements-dev.lock
```

Then run the lint gate, as CI does. It checks `python/src`, `tools` and
`tests` with the `ruff` version that the `dev` extra pins:

```sh
make lint
```

A behavior change needs a test at the run boundary. The determinism gate in
continuous integration records each Manifest that it lists two times and
compares the two Recordings bit for bit. The docstring of
`tools/determinism_gate.py` lists the Manifests. A change that breaks the gate
is a defect, not a flaky test.

## Documentation site

The [documentation site](https://stevie1704.github.io/sil/) renders the
Markdown in this repository. Nothing on it is a separate copy: edit the
canonical file. The site sources and the toolchain are in `site/`:
`mkdocs.yml` (navigation and checks), `index.md` (the landing page),
`overrides/` (the development banner) and `requirements.lock` (the pinned
toolchain, with hashes). `tools/docs_site.py` stages the published files at
build time and rewrites their links.

- **Build and check:** `make docs-site` installs the toolchain into
  `.venv-docs` and writes the site to `build/docs-site/html`. The build
  fails on a link to a missing page, anchor or file. A link to a checkout
  file that is not published, such as source code, an example or a proof,
  goes to that file on GitHub at the built revision. `make docs-serve`
  serves the site; run it again after an edit.
- **Add a page:** put the Markdown under `docs/` and add it to `nav` in
  `site/mkdocs.yml`. Each file under `docs/`, except `docs/agents/`, is
  published; a page that is not in `nav` is still built and found by
  search. Pages under `docs/proposals/` and `docs/research/` get a
  "Prospective material" notice. Write Mermaid diagrams as `mermaid` code
  blocks: GitHub and the site both render them.
- **Publish:** the `docs-site` workflow builds each pull request and
  deploys each push to `main` to GitHub Pages. This needs the repository
  setting *Settings → Pages → Build and deployment → Source: GitHub
  Actions*. The site is development documentation; `sil docs` serves the
  guides of an installed version, and `tools/release.py` packages those.

## Reporting

- A defect or a feature request: a [GitHub issue](https://github.com/Stevie1704/sil/issues).
- A vulnerability: never an issue. Follow [SECURITY.md](SECURITY.md).
