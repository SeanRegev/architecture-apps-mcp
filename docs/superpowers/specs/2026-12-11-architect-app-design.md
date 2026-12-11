---
ontology: true
type: spec
domain: architecture-apps-mcp
status: active
relatedTo: [architecture-apps-mcp]
summary: Design of a desktop app for architects that replaces Claude Desktop, runs the user's own Claude Code under the hood, and connects the six design apps with one click, with versions, projects, files and usage built in.
tags: [architect-app, desktop-app, tauri, rust, macos, bridges, versions, design]
related: [README, CLAUDE]
workspace: architecture-apps-mcp
discovered: 2026-12-11
verified: false
---

# Architect app: design

## 1. Intent and why

Architects tried the bridges (this repo) on a Mac, with AutoCAD, Rhino and the other apps, through Claude
Desktop. It was uncomfortable and often did not work:

- Claude did not see the bridges as open.
- The blue frame around the app never went away.
- Claude asked the user to write code, or to let it take full control of the computer.

The owner wants to **help architects**: one app where they chat with Claude and every technical step is a
button. It replaces Claude Desktop for them. Under the hood it runs the user's own Claude Code; the user never
sees a terminal, a settings file, or a permission maze.

**Success (owner's words):** an architect on a Mac clicks **Connect**, and Claude works in AutoCAD and Rhino.
Beyond that the app is "a whole app for this": versions ("git for architects"), projects, uploading files,
seeing context and usage.

### What the code says about the three failures

| Symptom | Cause found in the code |
|---|---|
| Claude doesn't see the bridges | `apps_status` only reports what the bridges answer. If the connection never started, or Rhino's plugin did not load, Claude sees nothing and can't say why. The Rhino plugin targets `net48`; Rhino 8 for Mac runs modern .NET, untested. Starting the connection is fragile even on Windows (the `arch-apps` server failed to start in the session that wrote this doc). |
| Blue frame never fades | On Mac the frame shows while AutoCAD live mode is on. Live mode ends only when Claude calls `autocad_end_live`; until then a 30 s health check keeps it alive for up to 2 hours (`autocad_mac.py`, `KEEPALIVE_MAX`). Nobody reliably knows when Claude is done. |
| Claude asks for code / computer control | `guides/core.md` forbids both. When it happens, Claude almost certainly had no working tools and improvised. |

### Other friction found today

Mac: AutoCAD needs `claude` typed for every live session, edits `acaddoc.lsp`, needs Screen Recording; each
Adobe app asks for Automation permission separately, and a "Don't Allow" sends the user into System Settings;
on the Claude Code route permissions are charged to Terminal; `uvx` is often not on desktop apps' PATH; the
glow needs `pyobjc`. Windows: AutoCAD not "as administrator" and no command running; Revit add-in unsigned
("Always Load"); apps open during setup need a restart. Both: no status screen, settings buried, duplicate
tools when both routes are installed, the timeline depends on the host's MCP Apps support, almost nothing yet
tried on real machines.

## 2. Goals, non-goals, anti-goals

**Goals**
- G1. On a Mac, an architect clicks Connect for AutoCAD or Rhino, and Claude works in it. (First milestone.)
- G2. A real chat (Hebrew and English, right-to-left correct): messages, pictures Claude takes, Approve/Deny
  buttons, file cards.
- G3. One Connect button and a status light per app: *connected / app closed / needs one thing from you*.
  When something needs the user, one plain step is shown ("Click OK on the macOS window").
- G4. The app owns the bridge lifecycle: starts the connection, ends AutoCAD live mode and fades the frame
  the moment Claude's turn ends.
- G5. Setup without a terminal: install Claude Code, sign in, bridges and Python inside the app.
- G6. Projects: a project is a folder, its version history and its conversations.
- G7. Versions in the app: the timeline as a real screen, plus buttons to save a version, go back, design
  options, approve (calling the existing `project.py` engine).
- G8. Upload files: drag a PDF, image or DWG into the chat, or into the project folder.
- G9. Context and usage in plain words: how full the conversation is, how much of the plan is left.
- G10. macOS and Windows from day one.

**Non-goals**
- Terminals, git worktrees, task queues, reviewers, multi-agent boards (that is CC-Dashboard).
- Our own Claude login, or our own calls to Anthropic with the user's subscription. The app only starts the
  user's own `claude`.
- Mobile or web versions. Linux.
- Replacing or changing CC-Dashboard.

**Anti-goals (a failure even if it technically works)**
- The architect ever sees a terminal, a port, JSON, Python, or a file path they have to type.
- Claude asks the user to write code or to allow screen/keyboard control.
- A blue frame, or AutoCAD live mode, that stays after Claude is done.
- A Connect button that shows green while Claude can't actually reach the app.
- Programmer words in the UI (see the word list in `CLAUDE.md`: version, option, approval, put aside...).

## 3. Constraints

- Users are non-programmers; Israeli/Hebrew market first. Hebrew file names and messages work everywhere.
- The AI always asks before saving a version, going back, tidying storage, or moving files. A button the user
  presses is the user's explicit request, so buttons may do these directly.
- The owner has no Mac and no real design apps. Mac and app behaviour must be tried by a pilot architect;
  automated tests use fake apps (as in this repo).
- A Mac app downloaded from the web must be signed and notarized, or recent macOS makes it very hard to open.
  That needs an Apple Developer account (paid, yearly). Windows: unsigned shows SmartScreen once.
- Users need their own Claude plan that includes Claude Code.
- This repo's rules carry over to the app's repo: `main` = release, work on `dev`, one focused PR at a time,
  tests, CI on Windows and macOS, coverage gate.

## 4. Approaches (decided: B)

**The deciding fact:** CC-Dashboard shows Claude in a terminal (a PTY running interactive `claude`). An
architect app needs a real chat. Claude Code's structured mode (`claude -p --input-format stream-json
--output-format stream-json`) sends messages, tool calls and results as data, which a chat screen can draw.
CC-Dashboard's core is built around the terminal mode.

| | Approach | Trade-off |
|---|---|---|
| A | New window on CC-Dashboard's core (`cc-core`), extended with a chat-style session | Usage, context, hook status, connection settings and saved state already work. But the core is built around terminals, worktrees, tasks and reviewers; every architect change risks CC-Dashboard; the core needs Mac work anyway. |
| **B** | **Separate architect app (Rust, Tauri) that re-uses CC-Dashboard's proven designs** | **Everything designed for architects and the Mac, CC-Dashboard untouched. Two codebases: fixes don't flow between them.** |
| C | Keep Claude Desktop, add a small helper (status lights, Connect, ends live mode) | Cheapest, but no file upload, usage, real chat or projects screen: doesn't replace Claude Desktop. Dropped. |

**Picked: B (owner, 2026-12-11), built in Rust (owner, 2026-12-11)** for speed: a small download, little
memory and a fast start. Claude's and the apps' own speed is unchanged. The two products want opposite things (many terminals for developers vs one
calm chat per project for architects); the pieces worth sharing are small enough to copy.

## 5. The design

### 5.1 Parts and order

The work is three linked projects. Each gets its own plan; this doc covers all three, in detail for the first.

1. **P1, first milestone: Mac bridges + thin app.** Bridges that work on a Mac for AutoCAD and Rhino, and the
   app with chat, Connect and status for those two. Ends with a pilot architect on a Mac (G1).
2. **P2: Versions, projects, files.** Timeline screen, version buttons, projects list, upload (G6 to G8).
3. **P3: Everything else.** Revit and the Adobe apps in the app, usage and context screen (G9), signing and
   installers, updates.

Step 0, before P1: a **throwaway trial** (no tests, not kept) of structured-mode Claude Code with
`arch-apps` on a Mac and on Windows, confirming:
- chat messages and tool calls arrive as data;
- permission questions can be answered from the app (e.g. `--permission-prompt-tool`, or hooks);
- hooks still fire, so the app knows "working / needs you / done";
- which usage numbers exist (per-turn tokens and cost; whether account limits like the 5-hour meter appear in
  this mode, as they do in the terminal status line CC-Dashboard reads);
- how install and sign-in can run without the user seeing a terminal.
What it teaches comes back into this doc before P1's plan.

#### Step 0 findings (Windows, Claude Code 2.1.345, 2026-12-11)

- Input: one stream-json line per message: `{"type":"user","message":{"role":"user","content":"..."}}`.
- Output lines: `system` (subtypes `init`, `hook_started`, `hook_response`, ...), `assistant` (message.content: `text` and `tool_use` blocks), `user` (`tool_result` blocks, `is_error` on failure), `rate_limit_event` (five-hour and seven-day utilization 0–1, `resetsAt` in seconds), `result` (`total_cost_usd`, `usage`, `permission_denials`, `num_turns`).
- `arch-apps` connected first try through `--mcp-config` + `--strict-mcp-config`.
- MCP tools are deferred: Claude calls `ToolSearch` first, then the tool. Permission rules must always allow `ToolSearch`.
- Hooks fire in this mode (`SessionStart`, `PreToolUse` for every tool, `Stop` each turn; `Notification` never fired). A `PreToolUse` `permissionDecision` of `deny`/`allow` is honoured. With no decision, `-p` runs in **auto** mode and runs everything, so the app must pass `--permission-mode default` and decide every tool by hook.
- Account limits ARE available (`rate_limit_event`), so the usage screen can show the five-hour and weekly meters.
- **An `ANTHROPIC_API_KEY` in the environment overrides the claude.ai sign-in** (on the owner's machine it is invalid: every turn fails with 401, exit code still 0, and `claude auth status` still says logged in). The app starts `claude` without `ANTHROPIC_API_KEY` and `CLAUDECODE`, and checks sign-in the same way.
- The user's own hooks and plugins also run in this mode (Base's SessionStart hook printed into the stream). The app must isolate the session from user settings (try `--setting-sources` without `user`; not `--bare`, which skips the claude.ai sign-in).
- `--disallowedTools "Bash"` also removes `PowerShell` and `Monitor`. Built-ins seen: Task, Bash, CronCreate, CronDelete, CronList, DesignSync, Edit, EnterWorktree, ExitWorktree, Glob, Grep, ListAgents, ListMcpResourcesTool, McpTaskCheck, Monitor, NotebookEdit, PowerShell, PushNotification, Read, ReadMcpResourceDirTool, ReadMcpResourceTool, RemoteTrigger, ReportFindings, ScheduleWakeup, SendMessage, Skill, TaskStop, ToolSearch, WebFetch, WebSearch, Write.
- Silent install: not found in local help (`claude install` exists only once installed). B5 uses the official install script; verify then.
- Parsing tip: Python on Windows needs `PYTHONIOENCODING=utf-8` for Hebrew.
- Mac half: not run yet (pilot / CI).


### 5.2 Architecture

```
┌────────────────────── Architect app (Rust + Tauri, new repo) ──────────────────────┐
│ window (renderer): chat · app status lights + Connect · projects · versions · usage │
│ Rust core:                                                                          │
│   session manager ── runs the user's `claude` in structured mode, one per chat      │
│   status ─────────── Claude Code hooks → working / needs you / done   (from CC-D.)  │
│   usage ──────────── tokens, context %, limits                         (from CC-D.) │
│   connections ────── writes the MCP config: only arch-apps (from CC-D. Loadout)     │
│   bridge keeper ──── starts/checks the bridges, ends live mode + frame on "done"    │
│   setup ──────────── installs Claude Code, sign-in, permissions, add-ons            │
│ bundled: Python runtime + arch_apps_mcp package (this repo) + Rhino/Revit add-ons   │
└─────────────────────────────────────────────────────────────────────────────────────┘
          │ stdio MCP                                   │ direct calls (buttons)
          ▼                                             ▼
   arch-apps server (this repo) ──► AutoCAD · Rhino · Revit · Adobe apps · project.py
```

- **Session manager.** Each chat is a `claude` process in structured mode, started in the project folder, with:
  the app's MCP config holding only `arch-apps` (`--mcp-config`, strict, so the user's other servers don't leak
  in); screen/keyboard control and shell tools turned off (`--disallowedTools`); a session id so a chat can be
  resumed. The user's own Claude settings are never edited (as in CC-Dashboard).
- **Status.** Hooks passed with `--settings <file>` POST to the app, as in CC-Dashboard. "Done" (Stop hook)
  is the single signal the bridge keeper acts on.
- **Bridge keeper.** Owns what today depends on Claude remembering:
  - on Stop: end AutoCAD live mode and drop the glow markers (the same things `autocad_end_live` and
    `glow.end_all` do), so the frame fades every time;
  - Connect: open the app if needed, install or repair the add-on, run the real check, and show green only
    when a real round-trip to the app works;
  - when it can't fix something itself, one plain step for the user.
  How the app calls these (a small local command interface on the server, or running the Python functions
  directly) is left to the builder; the bridges stay usable from Claude Desktop and Claude Code as today.
- **Buttons that do things** (Connect, save a version, go back, approve) call the same Python code as the MCP
  tools. They do not go through Claude, so they're instant and cost nothing.
- **Bundled Python.** The app ships its own Python with this repo's package and its dependencies (including
  `pyobjc` on Mac). Nothing is downloaded behind the user's back; no `uv` on PATH needed.
- **Permissions on Mac.** Automation, Screen Recording and similar permissions are charged to the app (one
  name the user recognises). A setup screen asks for them in one place, with a picture of what to click.

### 5.3 P1 in detail: Mac bridges + thin app

**Bridges (this repo):**
- Rhino: build the plugin for Rhino 8's .NET as well as `net48` (Rhino 7 / Windows), and make it load on a Mac.
- AutoCAD for Mac: live mode ended by the app on "done" (above); the "type `claude`" step shown in the app as
  a single clear prompt with a picture, and the app watching for live mode to start, so the user isn't asked
  twice. Shorter idle and keep-alive limits when the app is in charge.
- A health check the app can call per app that does a real round-trip and returns a plain reason when it fails.

**App (new repo):**
- First run: check for Claude Code → install it if missing → sign in → Mac permissions → done. No terminal.
- Main screen: chat on one side, app status lights with Connect on the other (AutoCAD and Rhino in P1).
- Chat: text, Claude's pictures, Approve/Deny, Stop. Hebrew right-to-left.
- One project = one folder (pick a folder); one chat per project in P1.

**P1 is done when** a pilot architect on a Mac, from a fresh install: installs the app, signs in, clicks
Connect for AutoCAD and for Rhino, asks for a change in each, sees it happen, and sees the frame go when Claude
is done. Same on Windows. With automated tests against fake apps, CI on Mac and Windows.

### 5.4 P2 and P3 in outline

- **P2.** Timeline screen: reuse `apps/timeline.html` and `timeline.py`'s data, now drawn by the app instead of
  an MCP Apps host. Version buttons call `project.py` directly. Projects list (folders the user added, with
  their last version and picture). Upload: drag into the chat (attached to the message) or into the project
  folder (copied, never moved). Drawing compare (Phase 4 of this repo) lands in the timeline's detail panel
  when it exists.
- **P3.** Revit (Windows) and Illustrator, InDesign, Photoshop in the status panel. Usage screen: context
  fullness per chat and plan limits, in plain words ("this conversation is 70% full: start a new one soon").
  Signing (Apple notarization, Windows signing), installers (DMG, NSIS), update notice.

### 5.5 What carries over from CC-Dashboard (rewritten in Rust, not shared)

Hook relay and status engine; usage and context reading (status line relay where it applies, transcript
fallback); the MCP config writer (Loadout, including the Windows `cmd /c` rule for `.cmd` shims); finding the
`claude` executable; session ids and resume. These are JavaScript in CC-Dashboard, so they are rewritten in
Rust, following CC-Dashboard's behaviour and tests as the reference. Each module notes which CC-Dashboard file
it follows.

## 6. Decided by the owner

- Build a separate app (approach B), not on CC-Dashboard's core, not a helper next to Claude Desktop.
- First success: on a Mac, click Connect, Claude works in AutoCAD and Rhino.
- In scope for the app: chat with buttons, Connect per app, versions (git for architects), projects, file
  upload, context and usage.
- The app runs the user's own Claude Code (as CC-Dashboard does).
- The app is built in Rust (for speed).

## 7. Calls made by Claude (correct any)

- Tauri 2: Rust core, screens as web pages in the system web view (WKWebView on Mac, WebView2 on Windows),
  not a pure-Rust UI kit, because Hebrew right-to-left text and a rich chat work far better in a web view and
  `apps/timeline.html` can be reused. Screens in plain HTML/JS/CSS unless the builder needs more.
- A new repo for the app; this repo stays the bridges and gets the Mac fixes and a local command interface.
- No long-lived background service (unlike CC-Dashboard's `cc-core`): chats end when the app quits and are
  resumed by session id. Simpler; revisit if users want Claude to keep working with the window closed.
- Claude is limited to `arch-apps` and gets no screen/keyboard control or shell tools in the app.
- Bundled Python instead of `uv` downloading it at first run (the bridges stay Python; Rust starts them).
- Mac signing, DMG/NSIS installers and the update notice use Tauri's own bundler and updater.
- One chat per project in P1.
- Step 0 trial before P1's plan.

## 8. Open questions for the owner

1. **Apple Developer account.** Mac pilots can open an unsigned app with extra steps, but a real release needs
   signing and notarization (paid, yearly, in the owner's or a company's name). When, and in whose name?
2. **The app's name** (and whether it carries the "Architecture Apps" name).
3. **A pilot architect with a Mac** and AutoCAD or Rhino for P1's acceptance.

## 9. Left to the builder

Folder layout of the new repo; how the app calls the bridge keeper's Python; the exact structured-mode flags
(after Step 0); UI component choices; test harness (a fake `claude` that speaks structured mode, like
CC-Dashboard's `tests/fake-claude.js`, plus this repo's fake apps); CI layout; Rust crates (e.g. for processes,
the local hook server, JSON).
