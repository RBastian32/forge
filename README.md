# forge

forge plans, codes, reviews, judges and ships work through beads (`bd`), using headless model sessions only where judgment is needed. It replaces the loop-engineering harness.

- What it is and how it fits together: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
- Why it is built this way: [docs/DECISIONS.md](docs/DECISIONS.md)
- What has been built so far and how to try it: [docs/BUILD_LOG.md](docs/BUILD_LOG.md)

```sh
uv sync              # install
uv run pytest        # tests (no model calls)
uv run forge --help
```
