# Third-Party Notices

This project (`lmclaude-cycle`) is licensed under the MIT License (see [LICENSE](LICENSE)).

It includes adapted components from the following open-source project:

---

## Aider (`RepoMap` & Tree-sitter tag queries)

- **Project:** Aider — AI pair programming in your terminal
- **Repository:** https://github.com/Aider-AI/aider
- **License:** Apache License 2.0 (http://www.apache.org/licenses/LICENSE-2.0)
- **Included / Adapted Files:**
  - `src/repomap/aider_repomap.py` — extracted and adapted from `aider/repomap.py` (Tree-sitter AST parsing + Personalized PageRank repository signature map).
  - `src/repomap/queries/tree-sitter-language-pack/*.scm` — Tree-sitter tag query files distributed with Aider (originally sourced from `Goldziher/tree-sitter-language-pack`; see `src/repomap/queries/tree-sitter-language-pack/README.md` for per-grammar upstream licenses).
- **Summary of Modifications:**
  - Decoupled `aider/repomap.py` from internal Aider CLI helpers (`aider.dump`, `aider.waiting.Spinner`, `aider.special`, `tqdm`).
  - Redirected `.scm` query loading to the local `src/repomap/queries/` directory.
  - Added external SQLite cache directory redirection (in `src/repomap/repomap_runner.py`) so tag caches are kept in `%TEMP%` rather than inside target repositories.

```text
Licensed under the Apache License, Version 2.0 (the "License");
you may not use these files except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0

Unless required by applicable law or agreed to in writing, software
distributed under the License is distributed on an "AS IS" BASIS,
WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
See the License for the specific language governing permissions and
limitations under the License.
```
