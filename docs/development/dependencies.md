# Server Dependencies

`server/pyproject.toml` states which versions the server works with, as ranges. The server image
installs the exact versions in two lock files, with a hash for each file:

| File | Contents |
| --- | --- |
| `server/requirements.txt` | What the API and the general worker need, with the `s3` extra |
| `server/requirements-dev.txt` | The same versions, and what the tests need |

Two builds of one commit therefore get the same packages. The tools that build the Modelryx packages
themselves (hatchling, setuptools) are not locked, and are not part of the image. The STEP and FreeCAD
workers have their own dependency files, which are not covered here.

## Updating

Change the lock files after a change of the dependencies in `server/pyproject.toml`, and regularly to
get security fixes. With [uv](https://docs.astral.sh/uv/) installed, run in `server/`:

```sh
uv pip compile pyproject.toml --extra s3 --extra dev --universal --python-version 3.12 --generate-hashes --no-emit-package modelryx-worker-sdk --custom-compile-command "see docs/development/dependencies.md" -o requirements-dev.txt
uv pip compile pyproject.toml --extra s3 --universal --python-version 3.12 --generate-hashes --no-emit-package modelryx-worker-sdk --custom-compile-command "see docs/development/dependencies.md" -c requirements-dev.txt -o requirements.txt
```

This keeps the versions that are already locked. Add `--upgrade` to both commands to take the newest
ones, or `--upgrade-package NAME` for one package. Then rebuild and run the server tests.

`scripts/tests/test_requirements_lock.py` fails when the lock files do not fit `pyproject.toml`.
