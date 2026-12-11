---
ontology: true
type: plan
domain: architecture-apps-mcp
status: draft
summary: Implementation plan and session timeline for the architect app's Step 0 and first milestone (P1, Mac bridges + thin Rust/Tauri app), with P2 and P3 sessions outlined.
tags: [architect-app, tauri, rust, plan, sessions, p1, macos, bridges]
relatedTo: [architecture-apps-mcp]
related: [2026-12-11-architect-app-design]
workspace: architecture-apps-mcp
---

# Architect app, Step 0 + P1: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** An architect on a Mac (and on Windows) installs one app, signs in, clicks Connect for AutoCAD and Rhino, and Claude works in them; the blue frame goes when Claude is done.

**Architecture:** Two repos. This repo (`architecture-apps-mcp`) gets a small command interface for the app (`keeper`) and the Mac bridge fixes. A new repo (`architect-app`, renamed once the app has a name) holds a Tauri 2 app: a Rust core that runs the user's own `claude` in structured mode (stream-json), receives Claude Code hooks on a local HTTP server, and calls `keeper` for Connect / status / done; screens are plain HTML/JS/CSS in the system web view.

**Tech Stack:** Rust (stable), Tauri 2, tokio, serde/serde_json, a small HTTP server crate (builder's pick, e.g. axum or tiny_http), uuid; Python 3.12 (bundled, python-build-standalone) running `arch_apps_mcp`; GitHub Actions on `macos-latest` and `windows-latest`.

**Spec:** `docs/superpowers/specs/2026-12-11-architect-app-design.md`

## Global Constraints

- Users are non-programmers: the UI never shows a terminal, port, JSON, Python, or a path the user must type. Words: version, option, approval, put aside, go back, undo (see `CLAUDE.md`).
- Hebrew and English; every chat message and label renders right-to-left correctly when it is Hebrew (`dir="auto"`). Hebrew file names work everywhere.
- The app only starts the user's own `claude`. It never asks for the Claude login itself and never calls Anthropic's API.
- In the app, Claude gets only the `arch-apps` connection (`--strict-mcp-config`) and no screen/keyboard control and no shell: `--disallowedTools "Bash" "computer"` plus every non-`mcp__arch-apps__*` built-in that can run code (builder lists them from Step 0's init event).
- The user's own Claude settings files are never edited; app settings go through `--settings <file>`.
- A status light is green only after a real round-trip to the app succeeds.
- AutoCAD live mode and the blue frame end when Claude's turn ends (Stop hook), every time.
- macOS and Windows from the first commit; CI runs on both. This repo keeps its 90% coverage gate; the new repo gates the Rust core at 90% (`cargo llvm-cov`, Tauri command glue in `src-tauri/src/main.rs` excluded).
- Branches: `dev` is the working branch in both repos, PRs target `dev`, one focused PR per session, `main` only when asked.
- In this repo, uv commands need `--system-certs` on the owner's machine.

## Review Focus

1. **Claude Code missing or signed out at first run**: setup must say so in one line and fix it, never show a raw error. Pinned in Task B5 (`setup_reports_missing_claude`, `setup_reports_signed_out`).
2. **Stop arrives while a tool call is still running, or the app quits mid-turn**: `done` must not cut off a running AutoCAD job, and quitting must still end live mode. Pinned in Task A1 (`done_leaves_running_job`) and Task B4 (`quit_ends_live_mode`).
3. **Hebrew text and Hebrew file names** through the whole path (chat → claude → keeper → back): Task B3 (`chat_renders_hebrew_rtl`) and Task A1 (`status_with_hebrew_document_name`).
4. **The Python process or `claude` dies mid-session**: the status light goes grey with one plain line, the chat offers "Start again" and resumes by session id. Task B2 (`session_exit_is_reported`, `resume_uses_same_session_id`).
5. **Two windows / two copies of the app**: a second launch focuses the first (Tauri single-instance) so two `claude` processes never drive the same app. Task B1 (`second_instance_focuses_first`).

---

## Session timeline

One session = one Claude Code working session ending in one PR (or, for S0 and S7, a written result). Sessions in the two tracks can run side by side; arrows are the only hard orders.

| # | Session | Repo | Needs | Result |
|---|---|---|---|---|
| R1–R5 | Finish the decided restructure (R0 is the current branch) | this | — | Paths settle before bridge work starts |
| **S0** | Step 0 trial (throwaway) | scratch | — | Findings appended to the spec (§5.1) |
| **S1** | Task B1: Tauri skeleton, CI, event parser, fake claude | new | S0 | App opens on Mac + Windows in CI |
| **S2** | Task B2: chat session, MCP config, hooks + status | new | S1 | Fake Claude conversation works end to end |
| **S3** | Task B3: chat screen + Approve/Deny | new | S2 | A real-looking chat with buttons |
| **A1** | Task A1: `keeper` command interface | this | R5 | `status` / `connect` / `done` / `wait-live` / `tools` |
| **A2** | Task A2: Rhino plugin for Rhino 8's .NET too | this | R5 | `.rhp` multi-targeted, installer picks the right one |
| **A3** | Task A3: AutoCAD for Mac when the app is in charge | this | A1 | Short keep-alive, live mode watched by the app |
| **S4** | Task B4: status panel, Connect, done-on-Stop | new | S3, A1, A3 | Status lights and Connect for AutoCAD and Rhino |
| **S5** | Task B5: first-run setup + projects (pick a folder) | new | S4 | No terminal from install to first chat |
| **S6** | Task B6: bundled Python + installers (unsigned) | new | S5, A2 | DMG and Windows installer from a test-build workflow |
| **S7** | Pilot on a Mac (+ owner on Windows) | both | S6 | Fix list; P1 done when the spec's §5.3 test passes |
| S8–S11 | **P2** (planned after S7): timeline screen · version buttons · projects list · file upload | new | S7 | — |
| S12–S15 | **P3** (planned after P2): Revit + Adobe in the panel · usage/context screen · signing + updater · release | both | P2 | — |

About 12 sessions to the end of P1 (including R1–R5), about 20 to the end of P3. Calendar time depends mostly on the pilot (S7) and the Apple account (S14).

---

## S0: Step 0 trial (throwaway, no tests, not kept)

- [ ] On Windows (owner) and a Mac (pilot or CI `macos-latest`), run `claude -p --input-format stream-json --output-format stream-json --verbose --mcp-config=<file with arch-apps only> --strict-mcp-config --settings <hooks file>` and send two messages on stdin.
- [ ] Record, as short notes appended to the spec under §5.1 "Step 0 findings":
  1. the exact JSON shape of: system init, assistant text, tool_use, tool_result (with an image), result (usage, cost);
  2. whether `PreToolUse` and `Stop` hooks fire in this mode, and whether a `PreToolUse` hook that waits for an HTTP answer and prints `{"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"allow"|"deny"}}` controls the tool (the plan's chosen Approve/Deny mechanism; if it doesn't, use `--permission-prompt-tool` and note it);
  3. which account-limit numbers (5-hour meter) appear in this mode, if any;
  4. the commands that install Claude Code silently on Mac and Windows, and how to tell "installed" and "signed in" from a command's exit code, and how sign-in can be started so only a browser window shows;
  5. the list of built-in tool names in the init event, for the `--disallowedTools` list.
- [ ] Update Tasks B1–B5 below wherever a finding contradicts them, before S1 starts.

---

## Track A: this repo (`architecture-apps-mcp`)

Paths below are as on `dev` today; if R1–R5 moved a module, use its new place.

### Task A1: `keeper`, the app's command interface

**Files:**
- Create: `server/src/arch_apps_mcp/keeper.py`
- Test: `tests/test_keeper.py`

**Interfaces:**
- Consumes: `autocad.running()`, `autocad_mac.is_live()`, `autocad_mac.health_check(timeout)`, `autocad_mac.end_live(wait)`, `autocad_mac.job_running()`, `autocad_mac.ASK_USER`, `rhino.running()`, `revit.running()`, `adobe.running()`, `launcher.find(app)`, `launcher.launch(app)`, `installer.install_all()`, `glow.end_all(include_busy=False)`, the server's tool list.
- Produces (one JSON object on stdout, exit 0; exit 2 only for a wrong command):
  - `python -m arch_apps_mcp.keeper status` → `{"apps": {"<app>": AppState}}` for the six apps.
  - `... connect <app> [--seconds 120]` → `AppState` (opens the app if closed, installs/repairs the add-on, waits until connected or the time is up).
  - `... done` → `{"ended_live": bool, "released": true}`.
  - `... wait-live [--seconds 120]` → `{"live": bool}`.
  - `... tools` → `{"tools": [{"name": str, "read_only": bool}]}`.
  - `AppState = {"state": "connected"|"closed"|"needs_you"|"not_installed", "step": str, "document": str}`; `step` is one plain line in the user's words, `""` when connected.

- [ ] **Step 1: Write the failing tests** (use the fake apps from `tests/test_server_tools.py` / `tests/test_apps_sync.py` and `monkeypatch`):

```python
def test_status_lists_six_apps(fake_apps):
    out = run_keeper("status")
    assert set(out["apps"]) == {"autocad", "rhino", "revit", "illustrator", "indesign", "photoshop"}

def test_rhino_green_only_after_round_trip(fake_rhino_open_but_silent):
    assert run_keeper("status")["apps"]["rhino"] == {"state": "needs_you", "step": "Close Rhino and open it again.", "document": ""}

def test_autocad_mac_not_live_asks_one_line(mac, autocad_open_not_live):
    a = run_keeper("status")["apps"]["autocad"]
    assert a["state"] == "needs_you" and a["step"] == "Click in AutoCAD, type claude and press Enter."

def test_not_installed_when_launcher_finds_nothing(no_apps_installed):
    assert run_keeper("status")["apps"]["revit"]["state"] == "not_installed"

def test_status_with_hebrew_document_name(fake_rhino_doc):
    fake_rhino_doc("תוכנית קומה.3dm")
    assert run_keeper("status")["apps"]["rhino"]["document"] == "תוכנית קומה.3dm"

def test_connect_opens_closed_app_and_waits(fake_rhino_starts_after_2s): ...   # state == "connected"
def test_connect_gives_up_after_seconds(fake_rhino_never_answers): ...          # state == "needs_you", seconds=1
def test_done_ends_live_and_releases_glow(mac, autocad_live): ...                # ended_live True, stop.txt written, no active-*.txt left
def test_done_leaves_running_job(mac, autocad_live_with_busy_job): ...           # ended_live False, job not cut off
def test_done_is_harmless_when_nothing_runs(): ...                               # {"ended_live": False, "released": True}
def test_tools_marks_read_only(): ...       # apps_status read_only True, project_save False, 36 tools
def test_unknown_command_exits_2(): ...
```

- [ ] **Step 2:** Run `uv run --system-certs --no-cache --no-project --with ./server --with pytest python -m pytest tests/test_keeper.py -q`. Expected: FAIL (module missing).
- [ ] **Step 3:** Implement `main(argv: list[str]) -> int` and `status() -> dict`, `connect(app: str, seconds: float) -> dict`, `done() -> dict`, `wait_live(seconds: float) -> dict`, `tools() -> dict` in `keeper.py`. `done()` calls `end_live` only when `is_live()` and not `job_running()`, then `glow.end_all(include_busy=False)`. Step lines are copied from the README's troubleshooting table. `keeper` must not import `server` except inside `tools()` (keeps the other commands fast).
- [ ] **Step 4:** Run the tests: PASS. Run the full suite with coverage (command in `CLAUDE.md`): ≥ 90%, tool-surface snapshot unchanged.
- [ ] **Step 5:** Commit `Keeper: a command interface for the architect app (status, connect, done, wait-live, tools)`, PR to `dev`.

### Task A2: Rhino plugin that also targets Rhino 8's .NET

**Files:**
- Modify: `addons-src/rhino/ArchApps.Rhino.csproj` (multi-target `net48;net7.0`, RhinoCommon 8 for `net7.0`)
- Modify: `server/src/arch_apps_mcp/installer.py` (`install_rhino`: Rhino 8 gets the `net7.0` build, Rhino 7 the `net48` one)
- Modify: the add-on build workflow (commits both builds into `server/src/arch_apps_mcp/addons/rhino/net48/` and `.../net7.0/`)
- Test: `tests/test_bridges.py`

**Interfaces:**
- Produces: `installer.rhino_build_for(ver: str) -> Path` (`"8.0"` → `.../rhino/net7.0/ArchApps.rhp`, `"7.0"` → `.../rhino/net48/ArchApps.rhp`).

- [ ] **Step 1:** Tests: `test_rhino8_gets_net7_build`, `test_rhino7_gets_net48_build`, `test_rhino_install_mac_paths_for_both` (asserts the `.rhp` copied into `~/Library/Application Support/McNeel/Rhinoceros/packages/8.0/ArchApps/<version>/` is the `net7.0` one), `test_missing_net7_build_falls_back_to_net48`.
- [ ] **Step 2:** Run them: FAIL.
- [ ] **Step 3:** Change the csproj and `install_rhino`; implement `rhino_build_for`.
- [ ] **Step 4:** Tests PASS; the add-on workflow builds both targets green.
- [ ] **Step 5:** Commit `Rhino plugin: a build for Rhino 8's .NET as well as Rhino 7`, PR. Real loading on a Mac is checked in S7.

### Task A3: AutoCAD for Mac when the app is in charge

**Files:**
- Modify: `server/src/arch_apps_mcp/autocad_mac.py` (`KEEPALIVE_MAX` read from `ARCH_APPS_KEEPALIVE_MAX`, default stays 7200; the app sets 900)
- Modify: `server/src/arch_apps_mcp/guides/core.md` and `guides/autocad.md` (when `ARCH_APPS_HOST=app`: Claude asks for the `claude` step once and then waits, because the app watches for live mode and tells Claude)
- Test: `tests/test_autocad_connection.py`

**Interfaces:**
- Consumes: `keeper wait-live` (A1).
- Produces: env `ARCH_APPS_KEEPALIVE_MAX` (seconds, 60–7200), env `ARCH_APPS_HOST` (`"app"` or unset).

- [ ] **Step 1:** Tests: `test_keepalive_max_from_env` (900 → checks stop 900 s after the last step), `test_keepalive_max_clamped` (10 → 60, 99999 → 7200), `test_guide_mentions_app_wait_only_when_host_is_app`.
- [ ] **Step 2:** FAIL. **Step 3:** implement. **Step 4:** PASS, full suite ≥ 90%, tool-surface snapshot unchanged.
- [ ] **Step 5:** Commit `AutoCAD for Mac: shorter keep-alive and one ask when the architect app is in charge`, PR.

---

## Track B: new repo (`architect-app`)

### S0 amendments (binding for B1–B5; details in the spec, "Step 0 findings")

- B1 `ChatEvent`: `tool_use` arrives inside `assistant` message content; add `Limits { five_hour: f64, seven_day: f64, resets_at: u64 }` from `rate_limit_event`; `TurnDone` takes `total_cost_usd` and `usage` from `result`.
- B2 session args add `--permission-mode default`; the child process environment removes `ANTHROPIC_API_KEY` and `CLAUDECODE`; the session is isolated from the user's own hooks/plugins (builder verifies `--setting-sources` without `user`); test `env_strips_api_key`.
- B2 `--disallowedTools`: Bash, Write, Edit, NotebookEdit, CronCreate, CronDelete, RemoteTrigger, ScheduleWakeup, PushNotification, EnterWorktree, ExitWorktree, DesignSync (Bash also removes PowerShell and Monitor). Kept: Read, Glob, Grep, WebSearch, WebFetch, ToolSearch, Skill, Task and the arch-apps tools.
- B3 auto-allow list: `ToolSearch`, Read, Glob, Grep, and read-only arch-apps tools; every other tool asks.
- B5 sign-in check runs `claude auth status --json` with `ANTHROPIC_API_KEY` removed.

Layout:

```
src-tauri/src/main.rs        Tauri setup, commands (thin glue, excluded from coverage)
src-tauri/src/claude/locate.rs   find the user's claude
src-tauri/src/claude/events.rs   stream-json line → ChatEvent
src-tauri/src/claude/session.rs  one claude process per chat
src-tauri/src/mcp_config.rs      the arch-apps-only MCP config + settings file
src-tauri/src/hooks.rs           local hook server, status, Approve/Deny waits
src-tauri/src/keeper.rs          calls python -m arch_apps_mcp.keeper
src-tauri/src/setup.rs           first run: claude installed? signed in? Mac permissions
src-tauri/src/projects.rs        projects = folders the user added
src-tauri/src/bin/fake_claude.rs test stand-in that speaks stream-json
ui/index.html, ui/chat.js, ui/status.js, ui/setup.js, ui/style.css
```

Each Rust module follows the CC-Dashboard file named in its task; read that file's behaviour and tests first.

### Task B1: Skeleton, CI, event parser, fake claude

**Files:** create the repo with the layout above (empty modules except `events.rs`, `locate.rs`, `fake_claude.rs`), `.github/workflows/ci.yml` (matrix `macos-latest`, `windows-latest`: `cargo fmt --check`, `cargo clippy -D warnings`, `cargo llvm-cov --fail-under-lines 90`, `cargo tauri build --no-bundle`), `README.md`, `CLAUDE.md` (copy this repo's working rules).

**Interfaces:**
- Produces:
  - `enum ChatEvent { Init { session_id: String, tools: Vec<String> }, Text { text: String }, ToolUse { id: String, name: String, input: serde_json::Value }, ToolResult { id: String, is_error: bool, text: String, images: Vec<Vec<u8>> }, TurnDone { input_tokens: u64, output_tokens: u64, cost_usd: f64 }, Other }`
  - `fn parse_line(line: &str) -> Option<ChatEvent>` (`None` for blank or half lines).
  - `fn find_claude() -> Option<PathBuf>`: `ARCHAPP_CLAUDE` env first (tests), then PATH, then `~/.local/bin/claude` (`claude.exe` on Windows). Follows CC-Dashboard's `CC_CLAUDE` rule.
  - `fake_claude` binary: reads stream-json user messages on stdin, answers from a script file named in `FAKE_CLAUDE_SCRIPT` (lines of stream-json to print per turn), runs the hook command from `--settings` for `PreToolUse`/`Stop`.

- [ ] **Step 1:** Tests in `events.rs`: `parses_init`, `parses_text_hebrew` (text `"שלום"` round-trips), `parses_tool_use`, `parses_tool_result_with_png` (base64 image → bytes), `parses_result_usage`, `half_line_is_none`, `unknown_type_is_other` (shapes from S0 findings). In `locate.rs`: `env_override_wins`, `none_when_missing`. In `main.rs` setup: `second_instance_focuses_first` (single-instance plugin registered; asserted via the plugin's callback being set).
- [ ] **Step 2:** `cargo test`: FAIL. **Step 3:** implement. **Step 4:** `cargo test` PASS; CI green on both systems.
- [ ] **Step 5:** Commit `Skeleton: Tauri app, CI on Mac and Windows, Claude event parser, test stand-in`, PR.

### Task B2: Chat session, MCP config, hooks and status

**Files:** `claude/session.rs`, `mcp_config.rs`, `hooks.rs`, tests beside them. Follows CC-Dashboard `packages/core/src/loadout.js`, its hook relay and status engine.

**Interfaces:**
- Consumes: `parse_line`, `find_claude` (B1).
- Produces:
  - `fn write_mcp_config(dir: &Path, python: &Path, env: &[(String, String)]) -> io::Result<PathBuf>`: one server `arch-apps` = `python -m arch_apps_mcp.server`, env includes `ARCH_APPS_HOST=app`, `ARCH_APPS_KEEPALIVE_MAX=900`.
  - `fn write_settings(dir: &Path, hook_cmd: &Path, url: &str, token: &str) -> io::Result<PathBuf>`: hooks `PreToolUse`, `Stop`, `Notification`, `SessionStart`.
  - `struct HookServer { url: String, token: String }`, `HookServer::start() -> HookServer` on `127.0.0.1:0`; rejects requests without the token (401).
  - `enum Status { Working, NeedsYou, Idle, Exited }`; `HookServer::status(session: &str) -> Status`.
  - `struct SessionOptions { folder: PathBuf, session_id: Uuid, resume: bool }`; `Session::start(opts, &HookServer) -> Session`; `Session::send(&mut self, text: &str)`; `Session::events() -> Receiver<ChatEvent>`; `Session::stop(&mut self)`.
  - The app binary's hook subcommand: `architect-app hook <event>` reads the payload on stdin, POSTs it to `ARCHAPP_URL` with `ARCHAPP_TOKEN`, prints the server's answer (used by B3 for Approve/Deny).

- [ ] **Step 1:** Tests: `config_has_only_arch_apps`, `config_sets_app_env`, `windows_cmd_shims_use_cmd_c` (from loadout.js), `settings_never_written_to_user_dirs` (paths under the app's data dir only), `hook_without_token_is_401`, `stop_hook_sets_idle`, `pretooluse_sets_working`, `session_args_are_exact` (asserts `-p --input-format stream-json --output-format stream-json --verbose --session-id <id> --mcp-config=<file> --strict-mcp-config --settings <file> --disallowedTools …`), `conversation_with_fake_claude` (send `"שלום"`, receive Text then TurnDone, status Idle), `session_exit_is_reported` (fake exits → `Status::Exited`), `resume_uses_same_session_id` (`--resume <id>`).
- [ ] **Step 2:** FAIL. **Step 3:** implement. **Step 4:** PASS, coverage ≥ 90%.
- [ ] **Step 5:** Commit `Chat sessions: runs the user's Claude with only the bridges, status from hooks`, PR.

### Task B3: Chat screen and Approve/Deny

**Files:** `ui/index.html`, `ui/chat.js`, `ui/style.css`, `main.rs` commands `send_message`, `answer_permission`, `stop_turn`; Approve/Deny waiting in `hooks.rs`.

**Interfaces:**
- Consumes: `Session`, `HookServer`, `ChatEvent` (B2); `keeper tools` (A1) for the read-only list.
- Produces:
  - `HookServer::ask(session: &str, tool: &str, input: Value) -> Decision` waits for the user; `enum Decision { Allow, Deny }`; tools whose `read_only` is true are allowed without asking; no answer in 10 minutes → `Deny`.
  - Tauri events to the screen: `chat:event` (a `ChatEvent`), `chat:ask` `{ id, tool_label, summary }`, `chat:status` (`Status`).
  - Tool labels in plain words (e.g. `rhino_run_python` → "Make a change in Rhino"), one table in `ui/chat.js`.

- [ ] **Step 1:** Rust tests: `read_only_tool_allowed_without_asking`, `changing_tool_waits_for_answer`, `deny_reaches_claude` (fake claude sees `permissionDecision: "deny"`), `no_answer_denies_after_timeout` (timeout injectable, 50 ms). UI tests (run in CI with Playwright against `ui/` served statically with a fake event feed): `chat_renders_hebrew_rtl` (a Hebrew message element has `dir` resolving to `rtl`), `picture_shows_inline`, `ask_shows_two_buttons_with_plain_label`, `stop_button_calls_stop_turn`, `no_programmer_words` (rendered text contains none of: `MCP`, `JSON`, `python`, `port`, `stdin`).
- [ ] **Step 2:** FAIL. **Step 3:** implement. **Step 4:** PASS.
- [ ] **Step 5:** Commit `Chat screen with pictures, Approve/Deny and Stop`, PR.

### Task B4: Status panel, Connect, done-on-Stop

**Files:** `keeper.rs`, `ui/status.js`, `main.rs` commands `apps_status`, `connect_app`.

**Interfaces:**
- Consumes: keeper `status`, `connect`, `done`, `wait-live` (A1, A3); `Status` changes (B2).
- Produces: `fn keeper(python: &Path, args: &[&str]) -> Result<Value, KeeperError>` (`ARCHAPP_KEEPER` env overrides the command in tests); `AppState` mirrored as a Rust struct; a status refresh every 5 s while the window is visible; `done` called on every transition to `Idle` or `Exited`, and on app quit.

- [ ] **Step 1:** Tests: `status_parses_keeper_output`, `keeper_failure_shows_grey_with_line` (state "needs_you", step "Something went wrong connecting. Click Connect to try again."), `stop_calls_done_once`, `exit_calls_done`, `quit_ends_live_mode`, `connect_autocad_mac_shows_step_then_waits_live` (needs_you → calls `wait-live`, light turns green when it returns live), UI: `panel_shows_autocad_and_rhino_only_in_p1`, `green_only_when_connected`.
- [ ] **Step 2:** FAIL. **Step 3:** implement. **Step 4:** PASS.
- [ ] **Step 5:** Commit `App status lights, Connect, and the frame goes when Claude is done`, PR.

### Task B5: First-run setup and projects

**Files:** `setup.rs`, `projects.rs`, `ui/setup.js`, `main.rs` commands `setup_state`, `install_claude`, `sign_in`, `add_project`, `list_projects`.

**Interfaces:**
- Consumes: S0 findings (install and sign-in commands), `find_claude` (B1).
- Produces:
  - `enum SetupStep { InstallClaude, SignIn, MacPermissions, Ready }`; `fn setup_state() -> SetupStep`.
  - `fn install_claude() -> Result<(), SetupError>` (runs the official installer with no visible window), `fn sign_in() -> Result<(), SetupError>` (starts sign-in so only the browser shows).
  - Mac permissions screen: one card per permission (Automation for each Adobe app, Screen Recording for AutoCAD pictures) with a picture and an "Open the setting" button (opens the exact System Settings pane).
  - `struct Project { name: String, folder: PathBuf, session_id: Uuid }`; `add_project(folder)`, `list_projects()`; saved in the app's data dir; one chat per project, resumed by `session_id`.

- [ ] **Step 1:** Tests: `setup_reports_missing_claude`, `setup_reports_signed_out`, `ready_when_installed_and_signed_in`, `install_failure_is_one_plain_line`, `mac_permissions_step_only_on_mac`, `project_with_hebrew_folder_name`, `same_project_resumes_same_session`, `removing_project_keeps_the_folder`.
- [ ] **Step 2:** FAIL. **Step 3:** implement. **Step 4:** PASS.
- [ ] **Step 5:** Commit `First-run setup without a terminal, and projects`, PR.

### Task B6: Bundled Python and installers

**Files:** `scripts/bundle-python.sh` / `.ps1` (download python-build-standalone 3.12 for the target, `pip install --target` this repo's `server` package at a pinned tag/commit, including `pyobjc` on Mac and `pywin32` on Windows), `src-tauri/tauri.conf.json` (resources, DMG + NSIS targets, unsigned), `.github/workflows/test-build.yml` (manual: builds both, uploads artifacts, publishes nothing).

**Interfaces:**
- Produces: `fn bundled_python() -> PathBuf` (resource dir), used by B2's `write_mcp_config` and B4's `keeper`.

- [ ] **Step 1:** Tests: `bundled_python_path_per_os`, CI smoke step: the built app's bundled Python runs `-m arch_apps_mcp.keeper status` and prints JSON with six apps.
- [ ] **Step 2:** FAIL. **Step 3:** implement. **Step 4:** PASS; test build produces a `.dmg` and a Windows installer.
- [ ] **Step 5:** Commit `Bundled Python and Mac/Windows installers (unsigned test builds)`, PR.

---

## S7: Pilot (P1 acceptance)

- [ ] Owner on Windows, pilot architect on a Mac, each from a fresh install of the S6 test build: install → sign in → Connect AutoCAD → ask for a change → see it → frame goes; same for Rhino.
- [ ] Record what happened in a short note per step (worked / what they saw); every failure becomes an issue in the right repo.
- [ ] P1 is done when the spec's §5.3 test passes on both systems. Then plan P2 (S8–S11) with this skill.
