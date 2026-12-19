# Install request for AI coding agents (Claude Code, Codex CLI, Gemini CLI, ...)

You are an AI coding agent. The user gave you this file together with the folder where
**Engine Intelligence Core (EIC)** was unpacked or cloned. Install EIC, register its four
skills in your own skill system and record it in the AGENTS.md of your working folder, so that
the user can use it right away. Follow the steps in order and report at the end.

## Names used below

- `EIC_DIR`: the folder that contains this file (it has `pyproject.toml`, `src/eic/` and
  `skills/`). Use its absolute path.
- `WORK_DIR`: your current working folder, where the user made this request.
- `SKILLS`: `init_EngineCore`, `update_Engine`, `remap_EngineCore`, `reset_EngineCore`
  (each is `EIC_DIR/skills/<name>/SKILL.md`).

## Rules

- **Ask the user once, at the start (step 2), and then run to the end without stopping.** The
  only later questions allowed are overwriting a file that already exists and differs (a skill
  or an AGENTS.md line) and a failure you cannot fix.
- Do not edit, move or delete anything inside `EIC_DIR`, except that `eic setup` fills
  `EIC_DIR/runtime/` and `EIC_DIR/models/` (both git-ignored). Do not commit or push.
- Do not run `eic init` here: `/init_EngineCore` does that later, inside a game project.
- If a step fails twice for an unclear reason, stop and report the error message.

## Steps

1. **Check the prerequisites** (no question yet).
   - `python --version` must be 3.12 or newer. If not, stop and tell the user.
   - `git --version`: optional. Without git everything works except `/update_Engine`, which
     needs `EIC_DIR` to be a `git clone`. Note it for the report if `EIC_DIR/.git` is missing.

2. **Ask once.** Tell the user in a few lines what will happen and ask for one yes:
   - `pip install -e` of EIC: tree-sitter and three grammar packages, a few MB.
   - `eic setup`: about 700 MB into `EIC_DIR/runtime/` and `EIC_DIR/models/` (a pinned
     llama.cpp `llama-server` build from GitHub `ggml-org/llama.cpp`, Vulkan and CPU variants
     where both exist, and `Qwen3-Embedding-0.6B-Q8_0.gguf` from Hugging Face `Qwen`), each
     file checked by SHA256. It then starts the local embedding server and embeds one test
     sentence. The server listens on 127.0.0.1 only and stops after 30 idle minutes.
   - Copying four skills into the agent's skill folder and adding one line to `WORK_DIR/AGENTS.md`.
   If the user says no to the download, still do steps 3, 4, 6 and 7, skip step 5, and say in
   the report that every EIC command then needs `--no-embed` until `eic setup` is run.

3. **Install EIC:**
   ```
   python -m pip install -e "<EIC_DIR>"
   ```
   Add extras only if the user asked: `learn` (scikit-learn) for
   `eic tune --method logreg|gbdt`, `dev` (pytest, ruff, mypy) to develop EIC, e.g.
   `-e "<EIC_DIR>[dev,learn]"`. Keep the editable (`-e`) install: `/update_Engine` updates
   the folder in place.

4. **Verify.** `eic --version` must print `eic <version>`, and `eic --help` must list `setup`,
   `agents-md`, `remap`, `reset`, `self-update`, `model` and `embed`. If `eic` is not found,
   `python -m eic` works the same way: use it for the rest of these steps and tell the user to
   put Python's `Scripts` (Windows) or `bin` folder on PATH.

5. **Set up embeddings in one command.** It downloads, verifies, starts `llama-server` (Vulkan
   first, CPU if Vulkan fails or cannot embed) and embeds a test sentence. Run it in the
   background if your tool times out long commands (the download is ~700 MB):
   ```
   eic setup
   ```
   Success: exit code 0 and a first line `ok: embeddings work (... dim 1024 ...)`. Re-running
   is safe: finished files are only re-verified and an interrupted download resumes.
   On failure (exit code 7, `E-EMBED`), act on the message once, then run `eic setup` again:
   - a network error: run it again (it resumes). Behind a mirror, set `EIC_LLAMA_BASE_URL`
     (a copy of the llama.cpp release folder) and/or `HF_ENDPOINT` (a Hugging Face mirror).
   - no network on this PC: download the files listed after `Files for --from` in the error on
     another PC, put them in one folder, and run `eic setup --from <folder>`.
   - "no prebuilt llama-server" for this platform: embeddings are not available here; tell the
     user to use `--no-embed` on each command.
   If it still fails, report the error and continue with steps 6 and 7.

6. **Register the skills** in your user-level skill folder. Copy each
   `EIC_DIR/skills/<name>/` folder as it is (keep the name and `SKILL.md`):

   | Agent | Destination |
   |---|---|
   | Claude Code | `~/.claude/skills/<name>/SKILL.md` |
   | Codex CLI | `$CODEX_HOME/skills/<name>/SKILL.md` (default `~/.codex/skills/`) |
   | Gemini CLI with Agent Skills | `~/.gemini/skills/<name>/SKILL.md` |
   | Gemini CLI without Agent Skills | `~/.gemini/commands/<name>.toml` with `description = "<description from the front matter>"` and `prompt = """<the SKILL.md body after the front matter>"""` |
   | Other agents | your own skill or custom-command mechanism; if you have none, skip and say so |

   `~` is the user's home folder (`%USERPROFILE%` on Windows). If your agent's documentation
   names another folder, use that instead. When a destination already exists and is identical,
   leave it; when it differs, ask before overwriting. The skills call only the `eic` command,
   so they do not depend on where `EIC_DIR` is.

7. **Record EIC in `WORK_DIR/AGENTS.md`.** Add this line (replace `<path>` with `EIC_DIR`,
   relative to `WORK_DIR` when it is inside it, otherwise absolute):
   ```
   - `<path>/` : Engine Intelligence Core (EIC), CLI `eic` that indexes Unity/Roblox/Unreal projects for agents. Skills: /init_EngineCore (add to a game project), /update_Engine, /remap_EngineCore, /reset_EngineCore. Usage: <path>/README.md <!-- eic-tool -->
   ```
   - Put it at the end of the `## Directory Map` section if there is one, else at the end of
     the file. Create `AGENTS.md` with that line if it does not exist.
   - If a line ending in `<!-- eic-tool -->` already exists, replace it instead of adding one.
   - If your agent reads another instruction file in `WORK_DIR` (for example `CLAUDE.md` or
     `GEMINI.md`) and that file does not include AGENTS.md, add the same line there too.

8. **Report** to the user in at most 6 lines: the installed version, the `eic setup` result
   (variant and dim, or the error), where each skill was registered, the AGENTS.md path, anything skipped, and that a new session (or a restart of
   the agent) may be needed before the skills appear. End with how to start:
   `cd <game project>` then `/init_EngineCore`.

## What the skills do

| Skill | Command it runs | Effect |
|---|---|---|
| `/init_EngineCore` | `eic init --engine <e>`, `eic agents-md` | Index the current game project into `.eic/` and add one line to its AGENTS.md |
| `/update_Engine` | `eic self-update --check`, `eic self-update` | Compare the `pyproject.toml` version with GitHub; if newer, `git pull --ff-only` and `pip install -e` |
| `/remap_EngineCore` | `eic remap`, then `eic remap --yes` | Delete the index, logs, feedback, caches and learned weights, and rebuild |
| `/reset_EngineCore` | `eic reset`, then `eic reset --yes` | Delete `.eic/` and the EIC line in AGENTS.md |

`remap` and `reset` only list what they would delete until `--yes` is given; the skills ask the
user in between.
