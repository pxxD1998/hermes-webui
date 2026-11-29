"""Profile-switch composer draft ownership (split from #6423).

A profile switch changes the per-client cookie. Any draft write issued after
that POST lands under the NEW profile and the backend correctly refuses it with
409, so the departing conversation's unsent text, staged files and restored
goal-continuation token have to be persisted while the OLD profile still owns
the cookie. The replacement New Chat then receives that exact owner and skips
its own cross-profile write.

The harness below runs the shipped ``switchToProfile`` in Node with stubs and
records the real call order; the static half pins the guards that make the
dictation / Voice Mode hooks optional (the follow-up ships independently).
"""

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

import pytest

ROOT = Path(__file__).parents[1]
PANELS_JS = ROOT.joinpath("static", "panels.js").read_text(encoding="utf-8")
BOOT_JS = ROOT.joinpath("static", "boot.js").read_text(encoding="utf-8")
I18N_JS = ROOT.joinpath("static", "i18n.js").read_text(encoding="utf-8")

NODE = shutil.which("node")


def _run_node(script: str, timeout: int = 30):
    handle = tempfile.NamedTemporaryFile(
        "w", suffix=".cjs", delete=False, encoding="utf-8", newline="\n"
    )
    try:
        handle.write(script)
        handle.close()
        return subprocess.run(
            [NODE, handle.name],
            cwd=ROOT,
            text=True,
            capture_output=True,
            timeout=timeout,
        )
    finally:
        try:
            os.unlink(handle.name)
        except OSError:
            pass


def _function(source: str, name: str, next_marker: str) -> str:
    start = source.find(f"function {name}(")
    if start < 0:
        start = source.find(f"async function {name}(")
    end = source.find(next_marker, start)
    assert start != -1 and end != -1, f"{name} function not found"
    return source[start:end].strip()


_HARNESS = r"""
const panelsSrc = %(panels)s;
function extractFunc(src, name) {
  const re = new RegExp('(?:async\\s+)?function\\s+' + name + '\\s*\\(');
  const start = src.search(re);
  if (start < 0) throw new Error(name + ' not found');
  let i = src.indexOf('{', start), depth = 1; i++;
  while (depth > 0 && i < src.length) {
    if (src[i] === '{') depth++;
    else if (src[i] === '}') depth--;
    i++;
  }
  return src.slice(start, i);
}
function makeEl(extra) {
  return Object.assign({
    style: {}, disabled: false, value: '',
    classList: { add() {}, remove() {}, toggle() {} },
    setAttribute() {}, querySelectorAll() { return []; },
  }, extra || {});
}
const order = [];
const msgEl = makeEl({ value: 'source draft words', focus() { order.push('focus'); } });
const els = {
  msg: msgEl,
  profileChip: makeEl(), profileChipLabel: makeEl(),
  titlebarProfileBtn: makeEl(), titlebarProfileLabel: makeEl(),
  fileInput: makeEl(), btnAttach: makeEl(), btnSavedPrompts: makeEl(),
  btnMic: makeEl(), btnVoiceMode: makeEl(),
};
global.$ = id => els[id] || null;
global.document = { activeElement: msgEl, querySelectorAll() { return []; } };
// Mirror the browser: disabling the focused composer blurs it to <body>.
global._composerControlSetDisabledReason = (control, reason, pending) => {
  control.disabled = !!pending;
  if (pending && global.document.activeElement === control) global.document.activeElement = null;
};
global.localStorage = { removeItem() {} };
global.window = %(window)s;
global.S = {
  activeProfile: 'default', activeProfileIsDefault: true,
  session: { session_id: 'old-session', profile: 'default', workspace: '/w', model: 'm', model_provider: 'p' },
  messages: [{ role: 'user', content: 'hi' }],
  pendingFiles: [],
};
var _profileSwitchGeneration = 0;
var _tabVisReconcilePending = 0;
var _profileSwitchInFlight = 0;
var _profileSwitchOpeningExistingSession = false;
var _workspacePanelMode = 'closed';
var _currentPanel = 'chat';
var _skillsData = null;
var _workspaceList = null;
global.showToast = (...args) => order.push(['toast', args[0]]);
global.t = value => value;
global.api = async (url) => {
  if (url === '/api/profile/switch') { order.push('switch-post'); return { active: 'vops', is_default: false, default_model: 'x', default_model_provider: 'p' }; }
  if (url === '/api/session/update') return {};
  throw new Error('unexpected API ' + url);
};
global._applyModelToDropdown = (model) => model;
global._modelStateForSelect = (_, model) => ({ model, model_provider: 'p' });
global._profileSwitchPanelLoad = async () => {};
global.syncTopbar = () => {};
global.renderSessionList = async () => {};
global._refreshProfileSwitchBackground = () => {};
global._saveComposerDraftNow = async (sid, text, files, contId, opts) => {
  order.push(['save', { sid, text, contId, ownerProfile: opts && opts.ownerProfile, composerDisabled: !!msgEl.disabled }]);
};
global._peekRestoredGoalContinuationDraft = () => ({ id: '0123456789abcdef0123456789abcdef', text: 'source draft words' });
global._isReadOnlySession = () => %(readonly)s;
global.newSession = async (flash, opts) => { order.push(['newSession', opts]); return { committed: true }; };
eval(extractFunc(panelsSrc, 'switchToProfile'));
(async () => {
  const result = await switchToProfile('vops');
  process.stdout.write(JSON.stringify({
    result,
    order,
    composerDisabledAtEnd: !!msgEl.disabled,
    savedText: msgEl.value,
  }));
})().catch(err => { console.error(err && err.stack || err); process.exit(1); });
"""


def _harness(*, window_hooks: bool, readonly: bool) -> str:
    if window_hooks:
        window = (
            "{ _voiceModeSuspendForContextSwitch(){ order.push('voice-suspend'); }, "
            "_stopAndSettleComposerDictation(){ order.push('dictation-settle'); return Promise.resolve(); } }"
        )
    else:
        window = "{}"
    return _HARNESS % {
        "panels": repr(PANELS_JS),
        "window": window,
        "readonly": "true" if readonly else "false",
    }


def _run(**kwargs):
    if NODE is None:
        pytest.skip("node is required for the browser behavior harness")
    proc = _run_node(_harness(**kwargs))
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def test_source_draft_is_saved_before_the_profile_cookie_changes():
    out = _run(window_hooks=False, readonly=False)
    kinds = [step if isinstance(step, str) else step[0] for step in out["order"]]
    assert "save" in kinds and "switch-post" in kinds and "newSession" in kinds
    assert kinds.index("save") < kinds.index("switch-post") < kinds.index("newSession"), (
        "the source draft must be persisted while the old profile still owns the "
        "cookie, and the replacement New Chat must run after the switch"
    )


def test_saved_owner_is_handed_to_the_replacement_new_chat():
    out = _run(window_hooks=False, readonly=False)
    save = next(step[1] for step in out["order"] if isinstance(step, list) and step[0] == "save")
    assert save["sid"] == "old-session"
    assert save["text"] == "source draft words"
    assert save["ownerProfile"] == "default"
    assert save["contId"] == "0123456789abcdef0123456789abcdef"
    new_session = next(step[1] for step in out["order"] if isinstance(step, list) and step[0] == "newSession")
    assert new_session["savedSourceDraft"] == {"session_id": "old-session", "profile": "default"}
    assert out["result"] is True


def test_the_composer_is_frozen_before_the_snapshot_and_released_after():
    out = _run(window_hooks=False, readonly=False)
    save = next(step[1] for step in out["order"] if isinstance(step, list) and step[0] == "save")
    assert save["composerDisabled"] is True, (
        "a keystroke during the awaited draft save would write text the snapshot "
        "never sees; the composer must be frozen first"
    )
    assert out["composerDisabledAtEnd"] is False
    assert out["savedText"] == "source draft words"
    assert "focus" in out["order"], "focus returns to the composer after the switch"


def test_read_only_sessions_are_never_written():
    out = _run(window_hooks=False, readonly=True)
    assert not [step for step in out["order"] if isinstance(step, list) and step[0] == "save"], (
        "imported/subagent sessions reject draft writes; the switch must skip them"
    )
    new_session = next(step[1] for step in out["order"] if isinstance(step, list) and step[0] == "newSession")
    assert new_session["savedSourceDraft"] is None


def test_dictation_hooks_run_before_the_snapshot_when_present():
    out = _run(window_hooks=True, readonly=False)
    kinds = [step if isinstance(step, str) else step[0] for step in out["order"]]
    assert kinds.index("voice-suspend") < kinds.index("dictation-settle") < kinds.index("save")


def test_the_follow_up_ships_without_the_dictation_follow_up():
    switch = _function(PANELS_JS, "switchToProfile", "\n\nfunction openProfileCreate")
    assert "typeof window._voiceModeSuspendForContextSwitch === 'function'" in switch
    assert "typeof window._stopAndSettleComposerDictation === 'function'" in switch
    assert "typeof _isReadOnlySession === 'function'" in switch


def test_the_switch_aborts_when_a_transcription_outlives_its_bound():
    switch = _function(PANELS_JS, "switchToProfile", "\n\nfunction openProfileCreate")
    settle = switch.index("window._stopAndSettleComposerDictation()")
    save = switch.index("await _saveComposerDraftNow(")
    assert settle < save, "dictation must settle before the snapshot"
    assert "Promise.race([" in switch
    assert "10000);" in switch
    assert "profile_switch_dictation_pending" in switch
    assert "profile_switch_dictation_pending" in I18N_JS


def test_the_error_message_exists_in_the_base_locale():
    assert "Dictation is still finishing" in I18N_JS
