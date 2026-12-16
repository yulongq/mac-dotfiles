"""Exercise Rex Lua actions and JXA helpers with Rex and AppKit stubbed."""

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

from test_dotfiles import ROOT, run


CLOSE_SOURCE = ROOT / "home/dot_config/rex/actions/confirm_close.lua"
QUOTE_SOURCE = ROOT / "home/dot_config/rex/actions/quote_selection.lua"


class RexActionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            cls.nvim = run("asdf", "which", "nvim").stdout.strip()
        except (FileNotFoundError, subprocess.CalledProcessError):
            cls.nvim = shutil.which("nvim")
        if not cls.nvim:
            raise unittest.SkipTest("nvim not found via asdf or PATH")

    def setUp(self):
        workspace = tempfile.TemporaryDirectory(prefix="mac-dotfiles-rex-")
        self.addCleanup(workspace.cleanup)
        self.base = Path(workspace.name)
        self.environment = {"HOME": str(self.base), "TMPDIR": str(self.base),
                            "PATH": os.environ["PATH"]}

    def lua(self, source, assertions):
        script = self.base / "test.lua"
        script.write_text('''
local actions = {}
local queued, calls, inputs, started, execs, kills = {}, {}, {}, {}, {}, 0
local process_by_block, status_by_block, modes_by_block, format_by_block = {}, {}, {}, {}
local view_response, describe_response, list_blocks_response
local close_error, start_error
local next_wait = { ok = true, stdout = "close\\n" }
local next_exec = { ok = true, stdout = "" }
local handle = {
  running = function() return true end,
  kill = function() kills = kills + 1 end,
  wait = function() return next_wait end,
}
rex = {
  action = function(value) actions[value.name] = value end,
  client = { queue = function(name, args) queued[#queued + 1] = { name = name, args = args } end },
  block = { call = function(plugin, method, args)
    if method == "process" then return process_by_block[args.block_id] end
    if method == "program_status" then return status_by_block[args.block_id] end
    if method == "modes" then return modes_by_block[args.block_id] end
    if method == "format" then return format_by_block[args.block_id] end
    if method == "input" then
      inputs[#inputs + 1] = args
      return {}
    end
    error("unexpected block call: " .. tostring(method))
  end },
  call = function(method, args)
    calls[#calls + 1] = { method = method, args = args }
    if method == "session.view" then return view_response end
    if method == "session.describe_block" then return describe_response end
    if method == "session.list_blocks" then return list_blocks_response end
    if close_error then return nil, close_error end
    return {}
  end,
  exec = setmetatable({
    start = function(args, opts)
      started[#started + 1] = { args = args, opts = opts }
      if start_error then return nil, start_error end
      return handle
    end,
  }, {
    __call = function(_, args, opts)
      execs[#execs + 1] = { args = args, opts = opts }
      return type(next_exec) == "function" and next_exec(args, opts) or next_exec
    end,
  }),
}
''' + f'dofile({json.dumps(str(source))})\n' + '''
local ctx = { session_id = "fixture-session", block_id = "fixture-block" }
''' + assertions)
        # Neovim's declared LuaJIT runtime supplies Lua 5.1 semantics without
        # loading user configuration or requiring a running Rex server.
        result = subprocess.run(
            [self.nvim, "--headless", "-u", "NONE", "-i", "NONE", "-n", "-l", str(script)],
            env=self.environment, text=True, capture_output=True, timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_idle_close_is_undoable_and_propagates_errors(self):
        self.lua(CLOSE_SOURCE, '''
process_by_block[ctx.block_id] = { foreground = { name = "zsh", argv0 = "-zsh" } }
actions.confirm_close.run(ctx)
assert(#calls == 1 and calls[1].method == "block.close")
assert(calls[1].args.session_id == ctx.session_id and calls[1].args.block_id == ctx.block_id)
assert(calls[1].args.undoable == true)
assert(#started == 0)
close_error = "fixture close failure"
local ok, err = pcall(actions.confirm_close.run, ctx)
assert(not ok and err:find(close_error, 1, true), "close failure was swallowed")
''')

    def test_working_program_delegates_directly_to_rex_confirmation(self):
        self.lua(CLOSE_SOURCE, '''
status_by_block[ctx.block_id] = { records = { { state = "working" } } }
actions.confirm_close.run(ctx)
assert(#queued == 1 and queued[1].name == "client.close")
assert(#started == 0 and #calls == 0)
''')

    def test_running_pane_confirmation_cancel_close_and_remote_routing(self):
        self.lua(CLOSE_SOURCE, '''
process_by_block[ctx.block_id] = { foreground = { name = "sh", argv0 = "sh" } }
next_wait = { ok = true, stdout = "cancel\\n" }
actions.confirm_close.run(ctx)
assert(#started == 1 and started[1].args[6] == "Pane" and started[1].args[7]:find("sh is still running", 1, true))
assert(#calls == 0)

next_wait = { ok = true, stdout = "close\\n" }
actions.confirm_close.run(ctx)
assert(kills == 1, "previous confirmation was not cancelled")
assert(#calls == 1 and calls[1].method == "block.close" and calls[1].args.undoable == true)

ctx.server = "remote-host"
view_response = {
  active_window_id = "w1",
  windows = { { window_id = "w1", focused_block_id = ctx.block_id, layers = { { blocks = { ctx.block_id, "other" } } } } },
}
actions.confirm_close.run(ctx)
assert(#queued == 1 and queued[1].name == "pane.close")

view_response.windows[1].layers[1].blocks = { ctx.block_id }
actions.confirm_close.run(ctx)
assert(#queued == 2 and queued[2].name == "client.tab.close")
''')

    def test_confirm_close_tab_summarizes_running_programs_and_respects_rex_asks(self):
        self.lua(CLOSE_SOURCE, '''
describe_response = { block = { window_id = "w1" } }
list_blocks_response = {
  blocks = {
    { block_id = "b1", window_id = "w1" },
    { block_id = "b2", window_id = "w1" },
    { block_id = "b3", window_id = "w1" },
    { block_id = "b4", window_id = "w1" },
    { block_id = "b5", window_id = "w2" },
  },
}
process_by_block = {
  b1 = { foreground = { name = "vim", argv0 = "vim" } },
  b2 = { foreground = { name = "python", argv0 = "/usr/bin/python3" } },
  b3 = { foreground = { name = "node", argv0 = "node" } },
  b4 = { foreground = { name = "tail", argv0 = "tail" } },
}
next_wait = { ok = true, stdout = "close\\n" }
actions.confirm_close_tab.run(ctx)
assert(#started == 1 and started[1].args[6] == "Tab")
assert(started[1].args[7] == "vim, python3, and 2 others are still running. Closing the tab will end them.", started[1].args[7])
local close_call = calls[#calls]
assert(close_call.method == "session.close_window" and close_call.args.window_id == "w1" and close_call.args.undoable == true)

status_by_block.b2 = { records = { { state = "blocked" } } }
actions.confirm_close_tab.run(ctx)
assert(#queued == 1 and queued[1].name == "client.tab.close")
''')

    def test_quote_selection_formats_multiline_quote_and_handles_fullscreen_pi(self):
        self.lua(QUOTE_SOURCE, '''
next_exec = function(args)
  if args[5] == "save" then return { ok = true, stdout = '{"count":1,"items":[]}' } end
  return { ok = true, stdout = "  line one\\n\\n    line two  \\n" }
end
process_by_block[ctx.block_id] = { foreground = { name = "claude", argv0 = "claude" } }
format_by_block[ctx.block_id] = { content = "❯ already typed " }
actions.quote_selection.run(ctx, {})
assert(#queued == 2 and queued[1].name == "pane.copy" and queued[2].name == "quote_selection" and queued[2].args.paste == true)

actions.quote_selection.run(ctx, { paste = true })
assert(#inputs == 2)
assert(inputs[1].parts[1].key == "cmd+c")
assert(#inputs[2].parts == 5)
assert(inputs[2].parts[1].paste == "\\n\\n")
assert(inputs[2].parts[2].paste == "> line one\\n")
assert(inputs[2].parts[3].paste == ">\\n")
assert(inputs[2].parts[4].paste == ">   line two\\n")
assert(inputs[2].parts[5].paste == "\\n")

-- Empty selection in fullscreen Pi falls back to Alt+Shift+Q.
inputs = {}
next_exec = function(args)
  if args[5] == "save" then return { ok = true, stdout = '{"count":2,"items":[]}' } end
  return { ok = true, stdout = "" }
end
process_by_block[ctx.block_id] = { foreground = { name = "pi", argv0 = "pi" } }
modes_by_block[ctx.block_id] = { modes = { { number = 1000, set = true } } }
actions.quote_selection.run(ctx, {})
actions.quote_selection.run(ctx, { paste = true })
assert(#inputs == 1 and inputs[1].parts[1].key == "alt+shift+q")
''')

    def test_close_alert_jxa_returns_decision_and_insets_rex_1_app_icon(self):
        body = re.search(r"local alert = \[=\[\n(.*?)\n\]=\]", CLOSE_SOURCE.read_text(), re.S).group(1)
        script = self.base / "alert.js"
        script.write_text('''
ObjC.import("Foundation");
function run(argv) {
const scenario = JSON.parse(argv[0]);
const state = { drawn: false, observerAdded: false, observerRemoved: false, timerCancelled: false, positioned: false };
const app = {
  setActivationPolicy() {},
  activateIgnoringOtherApps() {},
  performSelectorWithObjectAfterDelayInModes() {},
  abortModal() {},
};
const windowObj = {
  frame: { size: { width: 300, height: 150 } },
  setFrameOrigin(pt) { if (pt.x > 0) state.positioned = true; },
  orderFrontRegardless() {},
  center() {},
  animator: {},
};
const alertObj = {
  window: windowObj,
  addButtonWithTitle() {},
  layout() {},
  get runModal() { return scenario.response; },
};
const ui = (v) => v;
ui.NSApplication = { sharedApplication: app };
ui.NSRunningApplication = { runningApplicationsWithBundleIdentifier() {
  return { firstObject: { processIdentifier: 42, bundleURL: "bundle", icon: "bundle-icon" } };
}};
ui.NSUserDefaults = { alloc: { initWithSuiteName() {
  return { stringForKey() { return { js: scenario.icon }; } };
}}};
ui.NSBundle = { bundleWithURL() {
  return { imageForResource(name) {
    if (scenario.icon && name === "ShellAppIcon") {
      return { isNil() { return false; }, drawInRectFromRectOperationFraction() { state.drawn = true; } };
    }
    return { isNil() { return true; } };
  }};
}};
ui.NSImage = { alloc: { initWithSize() { return { lockFocus() {}, unlockFocus() {} }; } } };
ui.NSMakeSize = (w, h) => ({ width: w, height: h });
ui.NSMakeRect = (x, y, w, h) => ({ x, y, w, h });
ui.NSMakePoint = (x, y) => ({ x, y });
ui.NSZeroRect = {};
ui.NSCompositingOperationSourceOver = 0;
ui.NSAlert = { alloc: { init: alertObj } };
ui.NSWindowAnimationBehaviorNone = 0;
ui.CGWindowListCopyWindowInfo = () => [];
ui.kCGWindowListOptionOnScreenOnly = 0;
ui.NSScreen = { screens: { firstObject: { frame: { size: { height: 1000 } } } } };
ui.NSApplicationActivationPolicyAccessory = 1;
ui.NSNotificationCenter = { defaultCenter: {
  addObserverSelectorNameObject() { state.observerAdded = true; },
  removeObserver() { state.observerRemoved = true; },
}};
ui.NSApplicationDidResignActiveNotification = "resign";
ui.ConfirmCloseAlert = { alloc: { init: {} } };
ui.NSAnimationContext = { beginGrouping() {}, endGrouping() {}, currentContext: {} };
ui.CAMediaTimingFunction = { functionWithControlPoints() { return {}; } };
ui.NSModalPanelRunLoopMode = "modal";
ui.NSObject = { cancelPreviousPerformRequestsWithTarget() { state.timerCancelled = true; } };
ui.NSAlertFirstButtonReturn = 1000;
const fakeObjC = {
  import() {},
  deepUnwrap() { return [{ kCGWindowOwnerPID: 42, kCGWindowLayer: 0, kCGWindowBounds: { X: 100, Y: 100, Width: 800, Height: 600 } }]; },
  castRefToObject(x) { return x; },
  registerSubclass() {},
};
function invoke($, ObjC) {
''' + body + '''
return run(["Pane", "vim is still running."]);
}
const decision = invoke(ui, fakeObjC);
return JSON.stringify({ decision, state, icon: alertObj.icon });
}
''')
        for scenario, expected_decision, expected_drawn in (
            ({"response": 1000, "icon": "shell"}, "close", True),
            ({"response": 1001, "icon": None}, "cancel", False),
        ):
            result = subprocess.run(
                ["/usr/bin/osascript", "-l", "JavaScript", str(script), json.dumps(scenario)],
                env=self.environment, text=True, capture_output=True, timeout=10,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            actual = json.loads(result.stdout)
            self.assertEqual(actual["decision"], expected_decision)
            self.assertEqual(actual["state"]["drawn"], expected_drawn)
            self.assertTrue(actual["state"]["observerAdded"] and actual["state"]["observerRemoved"])
            self.assertTrue(actual["state"]["timerCancelled"] and actual["state"]["positioned"])


if __name__ == "__main__":
    unittest.main()
