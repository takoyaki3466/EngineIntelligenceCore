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

- Do not edit, move or delete anything inside `EIC_DIR`, except that `eic model pull` fills
  `EIC_DIR/runtime/` and `EIC_DIR/models/` (both git-ignored). Do not commit or push.
- Ask the user before installing Python packages, before the model download (step 4) and
  before overwriting a file that already exists and differs (a skill or an AGENTS.md line).
- Do not run `eic init` here: `/init_EngineCore` does that later, inside a game project.
- If a step fails twice for an unclear reason, stop and report the error message.

## Steps

1. **Check the prerequisites.**
   - `python --version` must be 3.12 or newer. If not, stop and tell the user.
   - `git --version`: optional. Without git everything works except `/update_Engine`, which
     needs `EIC_DIR` to be a `git clone`. Tell the user if `EIC_DIR/.git` is missing.

2. **Install EIC** (after the user agrees; it downloads tree-sitter and three small grammar
   packages, a few MB):
   ```
   python -m pip install -e "<EIC_DIR>"
   ```
   Add the `learn` extra (`-e "<EIC_DIR>[learn]"`, adds scikit-learn) only if the user wants
   `eic tune --method logreg|gbdt`. Keep the editable (`-e`) install: `/update_Engine` updates
   the folder in place.

3. **Verify.** `eic --version` must print `eic <version>`, and `eic --help` must list
   `agents-md`, `remap`, `reset`, `self-update`, `model` and `embed`. If `eic` is not found,
   `python -m eic --version` works the same way; tell the user to put Python's `Scripts`
   (Windows) or `bin` folder on PATH, and use `python -m eic` meanwhile.

4. **Fetch the embedding model** (after the user agrees; about 700 MB on Windows x64: a pinned
   llama.cpp `llama-server` build in its Vulkan and CPU variants from GitHub
   `ggml-org/llama.cpp`, and `Qwen3-Embedding-0.6B-Q8_0.gguf` from Hugging Face `Qwen`; on
   Linux and macOS only the CPU build). EIC needs it: semantic search is on by default and
   commands stop with `E-EMBED` without it. Run it in the background if your tool times out
   long commands:
   ```
   eic model pull
   ```
   It checks every file's SHA256; a second run only verifies. Then check it works:
   ```
   eic embed status
   ```
   It must show `installed: vulkan, cpu` (or `cpu`) and a `model:` path, and exit 0. The
   server starts by itself when a command needs it and stops after 30 idle minutes; `eic embed
   stop` stops it at once. If the download fails twice, report the error; the user can still
   use EIC with `--no-embed` on each command.

5. **Register the skills** in your user-level skill folder. Copy each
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

6. **Record EIC in `WORK_DIR/AGENTS.md`.** Add this line (replace `<path>` with `EIC_DIR`,
   relative to `WORK_DIR` when it is inside it, otherwise absolute):
   ```
   - `<path>/` : Engine Intelligence Core (EIC), CLI `eic` that indexes Unity/Roblox/Unreal projects for agents. Skills: /init_EngineCore (add to a game project), /update_Engine, /remap_EngineCore, /reset_EngineCore. Usage: <path>/README.md <!-- eic-tool -->
   ```
   - Put it at the end of the `## Directory Map` section if there is one, else at the end of
     the file. Create `AGENTS.md` with that line if it does not exist.
   - If a line ending in `<!-- eic-tool -->` already exists, replace it instead of adding one.
   - If your agent reads another instruction file in `WORK_DIR` (for example `CLAUDE.md` or
     `GEMINI.md`) and that file does not include AGENTS.md, add the same line there too.

7. **Report** to the user in at most 6 lines: the installed version, the `eic embed status`
   result, where each skill was registered, the AGENTS.md path, anything skipped, and that a new session (or a restart of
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
