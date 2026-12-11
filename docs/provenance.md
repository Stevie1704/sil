# Provenance side-car

[Documentation index](README.md) · [Running simulations](running.md)

Each Run that has loaded its Manifest writes a deterministic JSON record next
to its Recording: `<recording>.provenance.json`. `--provenance PATH` selects
another path. With `--no-recording`, the record goes next to the default
`out.mcap` location. A Run that has an output on a Replay input writes no
record ([Run contract](running.md#run-contract)).

## Provenance mode

`--provenance-mode full|external` selects who owns artifact identity. The
default is `full`. `sil-run`, `sil run` with or without diagnostics,
`sil benchmark` and `sil profile` accept the option. An unknown or a repeated
value is a usage error (exit `2`), and no Run starts. The option is an
invocation policy. It is not a Manifest field, so it does not change the
Manifest hash.

| Operation | `full` | `external` |
| --- | --- | --- |
| Hash the exact Manifest bytes | Yes | Yes |
| Resolve paths, check that files can be opened, check topology | Yes | Yes |
| Hash the runner, Clock shim, Native libraries, Process executables and files that commands name | Yes | No |
| Hash the output Recording | Yes | No |
| Verify a Replay input against its expected hash | Yes | Yes |
| Write the side-car | Yes | Yes |

The mode does not change Recording bytes, virtual scheduling, Message order,
Participant behavior or exit codes. An artifact that `full` rejects because it
cannot be resolved or opened, `external` also rejects. A Replay hash mismatch
is a configuration error in both modes.

## Schema version 2

The record has `schema_version` 2 and a top-level `provenance_mode`. All other
top-level members keep their names: `manifest_hash`, `sil`, `machine_class`,
`run_exit_code`, `artifacts` and `errors`.

Each digest is an object with a `digest_state` member. An artifact object also
has `path`.

| `digest_state` | Meaning | `path` | `sha256` | `reason` |
| --- | --- | --- | --- | --- |
| `calculated` | SiL calculated the digest of this Run. | Canonical | 64 hex digits | Not present |
| `omitted` | External ownership: SiL did not calculate a digest. It makes no statement about the file contents. | Canonical | null | Not present |
| `unresolved` | The path does not resolve to a regular file. | As requested | null | Text |
| `failed` | SiL could not read or hash the file. | Canonical | null | Text |
| `not_requested` | `recording` only: the Run was asked to write no Recording. | Not present | null | Not present |

```json
{"path": "/opt/sil/libcontroller.silp", "digest_state": "omitted", "sha256": null}
```

- `artifacts.runner`, and the `library`, `executable` and `file` member of each
  entry, always hold an artifact object. `artifacts.clock_shim` is null only
  when no Participant asks for the Clock shim.
- `recording` is a digest object without `path`: `calculated`, `omitted`,
  `failed` or `not_requested`. `omitted` says that the Run opened the Recording.
  It does not say that the file is complete. See `run_exit_code` for the outcome.
- An empty or zero digest never means omission. A null `sha256` never means
  that a check passed.
- `errors` still lists every `unresolved` or `failed` artifact and a failed
  Recording digest.
- Two equivalent Runs in one mode give the same record bytes. A record of
  `full` and a record of `external` differ.

## Recording digest

In `full` mode, the runner calculates the digest while it writes the Recording.
The digest includes each byte in file order: the header, Messages, chunks,
indexes, metadata, footer and final magic. Memory use does not grow with the
file. A normal Run does not read the file again after close. In `external` mode,
the runner does no output digest work.

| Case | Run outcome | `recording` in `full` mode |
| --- | --- | --- |
| The Recording closes correctly | Exit `0` | `calculated`, from the bytes written |
| A Participant fails, and the partial Recording closes correctly | Exit `1` | `calculated`, from the bytes written |
| A write or the close fails, for example on a full disk | Exit `1` | `calculated`, from one read of the file after close, so the digest is of the bytes on disk. `run_exit_code` and the failure report show that this file is not complete. |
| A write or the close fails, and the file cannot be read | Exit `1` | `failed`, with an entry in `errors` |
| The Run opened no Recording, for example after a Manifest error | Exit `2` | `failed`, with an entry in `errors`. An older file at that path is not the output of this Run, so SiL does not digest it. |

After the first failed write, the runner writes no more bytes to the file, and
the Run stops with exit `1`. In `external` mode the outcome is the same, and
`recording` is `omitted` for each Recording that the Run opened. A Run that
opened no Recording gives `failed` in both modes, with an entry in `errors`, and
SiL hashes nothing.

A `calculated` digest identifies the bytes when the runner closed the file. It
does not show that the file is unchanged after that time.

A record with `path` values only is not evidence of file contents. Do not read
an `omitted` digest as a verification, or as a statement that a file did not
change.

## Migrate from schema version 1

| Member | Version 1 | Version 2 |
| --- | --- | --- |
| `schema_version` | `1` | `2` |
| `provenance_mode` | Not present | `full` or `external` |
| Artifact object | `path`, `sha256` | `path`, `digest_state`, `sha256`, and `reason` on failure |
| Artifact that failed | null, and an `errors` entry | An object with `unresolved` or `failed`, and an `errors` entry |
| `recording` with a digest | `{"sha256": ...}` | `{"digest_state": "calculated", "sha256": ...}` |
| `recording` without a Recording | null | `{"digest_state": "not_requested", "sha256": null}` |
| `recording` with a failed digest | null | `{"digest_state": "failed", "sha256": null, "reason": ...}` |

A version 1 record keeps its meaning. A reader that needs a digest must check
`digest_state` in version 2, and must reject a record without a calculated
digest. In this repository, `sil recording export` reads both versions. It
binds a Run outcome to the source only through a digest that SiL calculated
([completeness](visualization.md#completeness)).

## Platform responsibility in external mode

Use `external` when a platform can bind its recorded identities to the actual
runner and inputs that SiL uses, for example with immutable artifacts or an
isolated immutable Run directory. `external` means that the caller owns
artifact identity. It does not mean that SiL verified a digest of the caller,
and SiL accepts no such digest.

The platform must:

- bind the identity of the actual runner and of every input to its execution
  record;
- hash the finalized Recording after the Run;
- associate the Manifest hash with these identities.

The Manifest hash is configuration identity. It is the SHA-256 of the exact
bytes of the Manifest file. It does not identify the contents of files that the
Manifest names: if you replace a library at the same path, the Manifest hash
does not change. If you parse and write the JSON again, the bytes and so the
hash can change.

If a wrapper does the same hashing synchronously, the total work does not
decrease. Other operations keep their own hashing and their defaults:
`sil check`, `sil bundle seal`, `sil bundle verify`, comparisons and the
integrity checks of a profile directory.

## Managed-platform example

`examples/managed-platform/platform_run.py` is a runnable example of these
duties. It needs no platform connector and no trace transport.

```sh
sil examples --dir examples
python examples/managed-platform/platform_run.py \
  --execution-id exec-0001 --workdir run-0001
```

| Duty | Where in the example | Where in `execution-record.json` |
| --- | --- | --- |
| Immutable inputs | `stage_inputs` makes a read-only Run directory. | `inputs[].path` |
| Input identities | `take_identities` gives a digest for the runner, the interpreter and the participant script. A real platform takes them from its artifact store. | `inputs[].platform_sha256` |
| Exact Manifest digest | The platform hashes the file bytes and compares them with `manifest_hash` in the side-car. | `manifest.sha256` |
| Resolved input paths | Each artifact path in the side-car must have an identity. If not, the example stops with exit `3`. | `inputs[].role` |
| Final output hash | The platform hashes the Recording after the Run. | `output.platform_sha256` |
| External execution record | `--execution-id` names the record of the platform. | `execution_id` |

SiL does not read this record and does not verify its digests. The side-car of
the Run still shows `omitted`. To keep the example self-contained, it hashes its
inputs for each execution. That work does not decrease the total. A platform
gains only if it already has these identities.
