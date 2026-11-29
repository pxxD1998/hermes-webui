"""Dictation / Voice Mode composer-ownership coverage (split from #6423).

The mic and Voice Mode producers write the composer asynchronously: a server
transcription, a recorder callback or a recognition lifecycle can land after the
pane moved to another conversation or profile. These cases pin that a superseded
producer only ever updates the owner it captured, and that the completion hook
survives a context-switch suspend.
"""

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import textwrap

import pytest


ROOT = Path(__file__).parents[1]
SESSIONS_JS = ROOT.joinpath("static", "sessions.js").read_text(encoding="utf-8")
UI_JS = ROOT.joinpath("static", "ui.js").read_text(encoding="utf-8")
BOOT_JS = ROOT.joinpath("static", "boot.js").read_text(encoding="utf-8")
MESSAGES_JS = ROOT.joinpath("static", "messages.js").read_text(encoding="utf-8")
PANELS_JS = ROOT.joinpath("static", "panels.js").read_text(encoding="utf-8")
WORKSPACE_JS = ROOT.joinpath("static", "workspace.js").read_text(encoding="utf-8")
COMMANDS_JS = ROOT.joinpath("static", "commands.js").read_text(encoding="utf-8")
I18N_JS = ROOT.joinpath("static", "i18n.js").read_text(encoding="utf-8")


def _run_node_script(script: str, *, timeout: int = 30):
    """Run a generated harness from a temp file instead of ``node -e``.

    Each harness carries the whole module prelude, which no longer fits in a
    single argv entry: Linux rejects it with E2BIG (MAX_ARG_STRLEN) and Windows
    with WinError 206. A ``.cjs`` file has no such limit and runs identically.
    """
    handle = tempfile.NamedTemporaryFile(
        "w", suffix=".cjs", delete=False, encoding="utf-8", newline=chr(10)
    )
    try:
        handle.write(script)
        handle.close()
        return subprocess.run(
            [shutil.which("node"), handle.name],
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
    end = source.find(next_marker, start)
    assert start != -1 and end != -1, f"{name} function not found"
    return source[start:end].strip()


def _new_session_function() -> str:
    start = SESSIONS_JS.find("async function newSession(")
    end = SESSIONS_JS.find("\n\n/**", start)
    assert start != -1 and end != -1, "newSession function not found"
    # The merged newSession() invalidates a superseded load at the pane hand-off
    # (#8356); a harness must declare that module state to run the source.
    return "var _loadingSessionId=null;\nvar _loadSessionGeneration=0;\n" + SESSIONS_JS[start:end]


def _wait_for_new_session_navigation_function() -> str:
    start = SESSIONS_JS.find("let _contextTransitionGeneration=0;")
    end = SESSIONS_JS.find("\nconst _newSessionPendingText", start)
    assert start != -1 and end != -1, "context-transition helper block not found"
    return SESSIONS_JS[start:end]


def _composer_authority_helpers() -> str:
    start = UI_JS.index("let _composerOwnershipTransition=null;")
    end = UI_JS.index("const OFFLINE_RECHECK_MS", start)
    return UI_JS[start:end]


def _voice_mode_block() -> str:
    sr = BOOT_JS.rindex("const SpeechRecognition=window.SpeechRecognition")
    start = BOOT_JS.rindex("(function(){", 0, sr)
    end = BOOT_JS.index("\n})();", BOOT_JS.index(
        "window._voiceModeImmediateSend=_voiceModeSend;")) + len("\n})();")
    owner_start = BOOT_JS.index("function _composerProducerOwnerState(")
    owner_end = BOOT_JS.index("\n\n(function(){", owner_start)
    return BOOT_JS[owner_start:owner_end] + "\n" + BOOT_JS[start:end]


def _review_race_production_helpers() -> str:
    names_and_markers = (
        ("_appendComposerText", "\n\nfunction insertSavedPromptIntoComposer"),
        ("insertSavedPromptIntoComposer", "\n\nfunction _seedSelectedTextRefineDraft"),
        ("_restoreComposerDraftAfterFailedSend", "\n\nasync function send("),
        ("_stashClarifyDraft", "\n\nfunction _resetClarifyCardState("),
    )
    return "\n\n".join(
        _function(MESSAGES_JS, name, marker) for name, marker in names_and_markers
    )


def _run_review_race_harness(schedule: str) -> dict:
    node = shutil.which("node")
    if not node:
        pytest.skip("node is required for the browser behavior harness")

    script = textwrap.dedent(
        f"""
        const assert = require('assert');
        {_composer_authority_helpers()}
        {_review_race_production_helpers()}
        {_wait_for_new_session_navigation_function()}
        {_new_session_function()}

        let _sessionSourceFilter = 'webui';
        let _activeProject = null;
        const NO_PROJECT_FILTER = '__none__';
        let _messagesTruncated = false;
        let _oldestIdx = 0;
        let _clarifySessionId = 'old-session';
        let _clarifySignature = 'sig';
        let resolveClear;
        const clearPromise = new Promise(resolve => {{ resolveClear = resolve; }});
        const saves = [];
        const sourceFile = {{name:'source.txt',size:1,type:'text/plain'}};
        const restoredFile = {{name:'restored.txt',size:2,type:'text/plain'}};
        const msg = {{
          value:'source draft', focus(){{}}, setSelectionRange(){{}}, dispatchEvent(){{}}
        }};
        const clarifyInput = {{value:'clarify answer'}};
        const elements = {{
          msg,
          clarifyInput,
          clarifySubmit: {{classList:{{contains(){{return false;}}}}}},
          btnNewChat: {{disabled:false,setAttribute(){{}}}},
          btnTitlebarNewChat: {{disabled:false,setAttribute(){{}}}},
          composerStatus: {{textContent:''}},
          modelSelect: {{value:''}},
        }};
        const $ = id => elements[id] || null;
        const S = {{
          session:{{session_id:'old-session',profile:'default',workspace:'/workspace',message_count:1}},
          messages:[{{role:'user',content:'existing'}}], pendingFiles:[sourceFile],
          toolCalls:[],activeProfile:'default',_profileSwitchWorkspace:null,
          _profileDefaultWorkspace:null,_pendingSessionToolsets:null,busy:false,activeStreamId:null,
        }};
        const window = {{_defaultModel:null}};
        const localStorage = {{setItem(){{}},getItem(){{return null;}},removeItem(){{}}}};
        const sessionStorage = {{setItem(){{}}}};
        const document = {{createElement(){{return {{dataset:{{}}}};}},getElementById:id=>elements[id]||null}};
        class Event {{ constructor(type,opts){{this.type=type;this.opts=opts;}} }}

        function _setNewSessionPending(){{}}
        function _newSessionPendingText(){{return 'Starting';}}
        function showToast(){{}}
        function setComposerStatus(){{}}
        function updateQueueBadge(){{}}
        function clearLiveToolCards(){{}}
        function autoResize(){{}}
        function updateSendBtn(){{}}
        function renderTray(){{}}
        function _rememberComposerPendingFiles(){{}}
        function _saveComposerDraftNow(sid,text,files,_contId,opts){{
          const profile=(opts&&opts.ownerProfile)||null;
          saves.push({{sid,text,files:[...(files||[])].map(f=>f.name),profile}});
          return Promise.resolve();
        }}
        function _restoreComposerDraft(draft){{
          msg.value=draft&&typeof draft.text==='string'?draft.text:'';
          S.pendingFiles=[];
        }}
        async function api(path){{
          assert.strictEqual(path,'/api/session/new');
          const schedule={json.dumps(schedule)};
          if(schedule==='failed-send'){{
            msg.value='';
            S.pendingFiles=[];
            _restoreComposerDraftAfterFailedSend('failed restore',[restoredFile],'old-session',clearPromise);
          }}else if(schedule==='failed-send-newer-source'){{
            msg.value='';
            S.pendingFiles=[];
            _restoreComposerDraftAfterFailedSend('failed restore',[restoredFile],'old-session',clearPromise);
            _composerAppendText('newer clarify','old-session','clarify-newer','default','block');
          }}else if(schedule==='clarify'||schedule==='clarify-terminal'||schedule==='clarify-abort'){{
            _stashClarifyDraft(schedule==='clarify-terminal'?'terminal':'expired');
            if(schedule==='clarify-abort')throw new Error('create failed');
          }}else if(schedule==='voice-clarify-abort'){{
            _composerSetText('source draft voice','source draft voice',null,'voice-producer');
            _stashClarifyDraft('expired');
            throw new Error('create failed');
          }}else if(schedule==='voice-then-prompt'){{
            _composerSetText('source draft voice','voice');
            insertSavedPromptIntoComposer('saved prompt');
          }}else if(schedule==='prompt-then-voice'){{
            insertSavedPromptIntoComposer('saved prompt');
            _composerSetText('source draft voice','voice');
          }}else if(schedule==='voice-prompt-voice'){{
            _composerSetText('source draft interim','interim',null,'voice-producer');
            insertSavedPromptIntoComposer('saved prompt');
            _composerSetText('source draft final','final',null,'voice-producer');
          }}else if(schedule==='voice-prompt-voice-abort'){{
            _composerSetText('source draft interim','interim',null,'voice-producer');
            insertSavedPromptIntoComposer('saved prompt');
            _composerSetText('source draft final','final',null,'voice-producer');
            throw new Error('create failed');
          }}
          return {{session:{{session_id:'new-session',profile:'default',workspace:'/workspace',
            messages:[],composer_draft:{{text:'',files:[]}},message_count:0}}}};
        }}
        function _hydrateTodosFromSession(){{}}
        function _rememberNewChatDraftSession(){{}}
        function _setActiveSessionUrl(){{}}
        function startSessionStream(){{}}
        function _setSessionViewedCount(){{}}
        function setStatus(){{}}
        function syncTopbar(){{}}
        function renderMessages(){{}}
        function loadDir(){{return Promise.resolve();}}
        function refreshSessionList(){{return Promise.resolve();}}

        (async()=>{{
          let error=null;
          try{{await newSession();}}catch(err){{error=err.message;}}
          if({json.dumps(schedule)}==='failed-send-after-swap'){{
            _restoreComposerDraftAfterFailedSend('failed restore',[restoredFile],'old-session',clearPromise);
          }}
          if({json.dumps(schedule)}==='failed-send'||{json.dumps(schedule)}==='failed-send-after-swap'||{json.dumps(schedule)}==='failed-send-newer-source'){{
            resolveClear();
            await Promise.resolve();await Promise.resolve();await Promise.resolve();
          }}
          if({json.dumps(schedule)}==='late-clarify-after-swap'){{
            _clarifySessionId='old-session';
            _stashClarifyDraft('expired');
            await Promise.resolve();await Promise.resolve();
          }}
          process.stdout.write(JSON.stringify({{
            error,
            activeSid:S.session&&S.session.session_id,
            text:msg.value,
            files:S.pendingFiles.map(f=>f.name),
            saves,
          }}));
        }})().catch(error=>{{console.error(error);process.exit(1);}});
        """
    )
    proc = _run_node_script(script, timeout=30)
    assert proc.returncode == 0, proc.stderr or proc.stdout
    return json.loads(proc.stdout)


# ── Dictation / Voice Mode ownership cases ────────────────────


def test_voice_mode_send_preserves_buffered_transcript_across_new_session_handoff():
    node = shutil.which("node")
    if not node:
        pytest.skip("node is required for the browser behavior harness")

    script = textwrap.dedent(
        f"""
        const assert = require('assert');
        {_composer_authority_helpers()}

        var _newSessionInFlight = null;
        let resolveInflight;
        const sendCalls = [];
        const S = {{
          activeProfile:'default',
          session:{{session_id:'old-session',profile:'default'}},
          pendingFiles:[],
          busy:false,
        }};
        const ta = {{value:''}};
        function makeEl(){{
          return {{
            style:{{}}, disabled:false, textContent:'', className:'', innerHTML:'',
            classList:{{add(){{}},remove(){{}},toggle(){{}},contains(){{return false;}}}},
            setAttribute(){{}}, getAttribute(){{return null;}},
            addEventListener(){{}}, removeEventListener(){{}},
          }};
        }}
        const elements = {{
          msg: ta, btnVoiceMode: makeEl(), voiceModeBar: makeEl(),
          voiceModeIndicator: makeEl(), voiceModeLabel: makeEl(), btnMic: makeEl(),
        }};
        const $ = id => elements[id] || null;
        const srInstances = [];
        class FakeSpeechRecognition {{
          constructor(){{ srInstances.push(this); }}
          start(){{}} stop(){{}} abort(){{}}
        }}
        const window = {{
          SpeechRecognition: FakeSpeechRecognition,
          speechSynthesis: {{}},
          autoReadLastAssistant: null,
        }};
        const localStorage = {{
          store: {{'hermes-voice-mode-button':'true'}},
          getItem(k){{ return Object.prototype.hasOwnProperty.call(this.store,k)?this.store[k]:null; }},
          setItem(k,v){{ this.store[k]=String(v); }},
          removeItem(k){{ delete this.store[k]; }},
        }};
        const _locale = {{_speech:'en-US'}};
        const document = {{
          addEventListener(){{}}, removeEventListener(){{}},
          querySelectorAll(){{ return []; }}, querySelector(){{ return null; }},
          getElementById(){{ return null; }}, createElement(){{ return makeEl(); }},
          baseURI:'http://localhost/',
        }};
        function t(key){{ return key; }}
        function showToast(){{}}
        function stopTTS(){{}}
        function autoResize(){{}}
        function clearTimeout(){{}}
        function setTimeout(){{ return 0; }}
        function _micOriginNeedsSecureContext(){{ return false; }}
        function _micToastKeyForRecognitionError(){{ return null; }}
        function _clearBrowserTtsRecovery(){{}}
        function _setButtonTooltip(){{}}
        function send(){{ sendCalls.push({{value:ta.value, sid:S.session&&S.session.session_id}}); }}
        {_voice_mode_block()}

        (async()=>{{
          const flush = async()=>{{ for(let i=0;i<8;i++) await Promise.resolve(); }};

          // A New Session ownership handoff is pending while the visible
          // composer is empty.
          _newSessionInFlight = new Promise(resolve => {{ resolveInflight = resolve; }});
          const transition = _beginComposerOwnershipTransition('old-session','default');

          // Voice Mode starts listening during the pending handoff, so its
          // lifecycle producer token resolves to the destination owner.
          elements.btnVoiceMode.onclick();
          const recognition = srInstances[srInstances.length-1];
          assert.ok(recognition, 'voice mode did not start listening');

          // The recogniser finalises a transcript while the handoff is still
          // pending; programmatic producers buffer it for the destination.
          const results = [{{0:{{transcript:'hello world'}}, isFinal:true}}];
          results.length = 1;
          recognition.onresult({{ resultIndex:0, results }});
          const afterRecognize = ta.value;
          const buffered = (typeof _composerPendingText==='function')
            ? _composerPendingText() : null;

          // Silence fires the auto-send path while the handoff is still pending.
          window._voiceModeImmediateSend();
          const sendCallsAfterSend = sendCalls.slice();
          const pendingAfterSend = (typeof _composerPendingText==='function')
            ? _composerPendingText() : null;

          // The handoff settles the way newSession() settles it: the
          // destination binds, its draft restores, buffered text drains, and
          // only then may send() capture the spoken prompt.
          _bindComposerOwnershipDestination(transition,'new-session','default');
          S.session = {{session_id:'new-session',profile:'default'}};
          ta.value = '';
          _drainComposerOwnershipTransition(transition);
          const drainedValue = ta.value;
          resolveInflight();
          await flush();

          process.stdout.write(JSON.stringify({{
            buffered,
            pendingAfterSend,
            drainedValue,
            afterRecognize,
            sendCallsAfterSend,
            sendCalls,
          }}));
        }})().catch(error=>{{console.error(error);process.exit(1);}});
        """
    )
    proc = _run_node_script(script, timeout=30)
    assert proc.returncode == 0, proc.stderr or proc.stdout
    result = json.loads(proc.stdout)

    assert result["sendCallsAfterSend"] == [], result
    assert result["drainedValue"] == "hello world", result
    assert result["sendCalls"] == [
        {"value": "hello world", "sid": "new-session"}
    ], result
    assert result["pendingAfterSend"] == "hello world", (
        "voice auto-send cleared the buffered transcript instead of preserving it"
    )
    assert result["buffered"] == "hello world"
    assert result["afterRecognize"] == ""


def test_abort_shadow_preserves_destination_voice_then_source_clarify_order():
    result = _run_review_race_harness("voice-clarify-abort")

    assert result["error"] == "create failed"
    assert result["activeSid"] == "old-session"
    assert result["text"] == "source draft voice\n\nclarify answer"


@pytest.mark.parametrize(
    ("schedule", "expected"),
    [
        ("voice-then-prompt", "voice\n\nsaved prompt\n\n"),
        ("prompt-then-voice", "saved prompt\n\nvoice"),
    ],
)


def test_saved_prompt_and_voice_producers_compose_in_arrival_order(schedule, expected):
    result = _run_review_race_harness(schedule)

    assert result["activeSid"] == "new-session"
    assert result["text"] == expected


def test_voice_final_replaces_its_interim_slot_without_dropping_saved_prompt():
    result = _run_review_race_harness("voice-prompt-voice")

    assert result["activeSid"] == "new-session"
    assert result["text"] == "final\n\nsaved prompt\n\n"


def test_aborted_create_preserves_voice_final_and_interleaved_saved_prompt():
    result = _run_review_race_harness("voice-prompt-voice-abort")

    assert result["error"] == "create failed"
    assert result["activeSid"] == "old-session"
    assert result["text"] == "source draft final\n\nsaved prompt\n\n"


def test_voice_mode_callback_uses_immutable_lifecycle_producer_token():
    start = BOOT_JS.index("function _startListening(){")
    end = BOOT_JS.index("\n  function _voiceModeSend(){", start)
    lifecycle = BOOT_JS[start:end]

    assert "const lifecycleProducerToken=" in lifecycle
    assert "null,lifecycleProducerToken" in lifecycle
    assert "_recognition=new SpeechRecognition()" in lifecycle
    assert "const lifecycleRecognition=_recognition" in lifecycle
    assert lifecycle.count("_recognition!==lifecycleRecognition") >= 3


def test_voice_mode_lifecycle_b_text_survives_late_a_callback():
    node = shutil.which("node")
    if not node:
        pytest.skip("node is required for the browser behavior harness")
    start = BOOT_JS.index("function _startListening(){")
    end = BOOT_JS.index("\n  function _voiceModeSend(){", start)
    start_listening = BOOT_JS[start:end]
    script = textwrap.dedent(
        f"""
        class FakeSpeechRecognition {{ start(){{}} }}
        const SpeechRecognition=FakeSpeechRecognition;
        const localStorage={{getItem(){{return 'false';}}}};
        const _locale={{_speech:'en-US'}};
        const ta={{value:''}};
        let _voiceModeActive=true;
        let _voiceModeState='idle';
        let _recognition=null;
        let _voiceComposerProducerToken='voice-mode';
        let _silenceTimer=null;
        let producerSequence=0;
        let composerText='';
        let resizes=0;
        const calls=[];
        function _newComposerProducerHandle(){{
          producerSequence++;
          return Object.freeze({{producerToken:String(producerSequence)}});
        }}
        function _micOriginNeedsSecureContext(){{return false;}}
        function _clearBrowserTtsRecovery(){{}}
        function _setState(state){{_voiceModeState=state;}}
        function _deactivate(){{_voiceModeActive=false;}}
        function _voiceModeSend(){{}}
        function _voiceSilenceMs(){{return 1800;}}
        function _micToastKeyForRecognitionError(){{return null;}}
        function showToast(){{}}
        function t(value){{return value;}}
        function clearTimeout(){{}}
        function setTimeout(){{return 1;}}
        function autoResize(){{resizes++;}}
        function _composerSetText(value,transition,_owner,handle){{
          composerText=value;
          ta.value=value;
          calls.push({{value,transition,handle}});
        }}
        {start_listening}

        _startListening();
        const lifecycleA=_recognition;
        lifecycleA.onstart();
        _startListening();
        const lifecycleB=_recognition;
        lifecycleB.onstart();

        const result=text=>({{resultIndex:0,results:[Object.assign([{{transcript:text}}],{{isFinal:true}})]}});
        lifecycleB.onresult(result('live-b'));
        const beforeLateA={{composerText,calls:JSON.parse(JSON.stringify(calls)),resizes}};
        lifecycleA.onresult(result('late-a'));
        process.stdout.write(JSON.stringify({{
          beforeLateA,
          afterLateA:{{composerText,calls,resizes}},
        }}));
        """
    )
    proc = _run_node_script(script, timeout=30)
    assert proc.returncode == 0, proc.stderr
    result = json.loads(proc.stdout)
    assert result["beforeLateA"] == result["afterLateA"]
    assert result["afterLateA"] == {
        "composerText": "live-b",
        "calls": [{
            "value": "live-b",
            "transition": "live-b",
            "handle": {"producerToken": "2"},
        }],
        "resizes": 1,
    }


def test_voice_mode_completion_hook_survives_suspend_and_reactivation():
    """A context switch only suspends recognition; it must not strip the
    response-completion hook. Otherwise enabling Voice Mode afterwards leaves
    the next reply in 'thinking' with no listen restart."""
    node = shutil.which("node")
    if not node:
        pytest.skip("node is required for the browser behavior harness")
    start = BOOT_JS.index("const _origAutoRead=")
    end = BOOT_JS.index("  function _activate(){", start)
    hook_install = BOOT_JS[start:end]
    activate = _function(BOOT_JS, "_activate", "\n\n  function _deactivate")
    deactivate = _function(
        BOOT_JS, "_deactivate", "\n\n  // A profile/chat switch persists"
    )
    suspend = _function(
        BOOT_JS, "_suspendForContextSwitch", "\n\n  modeBtn.onclick=()=>{"
    )

    # Static guards: the suspend path must keep the hook, and activation must
    # reinstall it defensively.
    assert "_origAutoRead" not in suspend, (
        "the context-switch suspend must not restore the original "
        "autoReadLastAssistant; the completion hook has to stay installed"
    )
    assert "_installAutoReadHook()" in suspend
    assert "_installAutoReadHook()" in activate

    script = textwrap.dedent(
        f"""
        global.window={{}};
        let _voiceModeActive=false;
        let _voiceModeState='idle';
        let _voiceModeThinkingSid=null;
        let _browserTtsSuppressNextErrorRearm=false;
        let _recognition=null;
        let _silenceTimer=null;
        const _voiceComposerProducerToken={{producerToken:'voice'}};
        const ta={{value:''}};
        const modeBtn={{classList:{{add(){{}},remove(){{}}}},onclick:null}};
        const bar={{style:{{}}}};
        const S={{busy:false,session:{{session_id:'s'}}}};
        let baseReads=0,speaks=0,listens=0;
        function autoReadLastAssistant(){{baseReads++;}}
        function _speakResponse(){{speaks++;}}
        function _micOriginNeedsSecureContext(){{return false;}}
        function _startListening(){{listens++;_voiceModeState='listening';}}
        function _setState(value){{_voiceModeState=value;}}
        function showToast(){{}}
        function t(value){{return value;}}
        function _setButtonTooltip(){{}}
        function _clearBrowserTtsRecovery(){{}}
        function _clearVoiceMicRearm(){{}}
        function stopTTS(){{}}
        function _composerSetText(){{}}
        function autoResize(){{}}
        function _voiceModeSend(){{}}
        {hook_install}
        {activate}
        {deactivate}
        {suspend}
        _activate();
        const listensOnActivate=listens;
        _suspendForContextSwitch();
        const afterSuspend=window.autoReadLastAssistant;
        window.autoReadLastAssistant();
        const baseAfterSuspend=baseReads;
        _activate();
        _voiceModeState='thinking';
        window.autoReadLastAssistant();
        process.stdout.write(JSON.stringify({{
          listensOnActivate,
          afterSuspendIsBase:afterSuspend===autoReadLastAssistant,
          baseAfterSuspend,
          speaks,
          speaksCalledBase:baseReads,
        }}));
        """
    )
    proc = _run_node_script(script, timeout=30)
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout) == {
        "listensOnActivate": 1,
        "afterSuspendIsBase": False,
        "baseAfterSuspend": 1,
        "speaks": 1,
        "speaksCalledBase": 1,
    }


def test_late_raw_audio_attaches_to_owner_without_sending_visible_draft():
    node = shutil.which("node")
    if not node:
        pytest.skip("node is required for the browser behavior harness")
    start = BOOT_JS.index("async function _sendRawAudio(")
    end = BOOT_JS.index("\n\n  function _commitTranscript", start)
    send_raw = BOOT_JS[start:end]
    script = textwrap.dedent(
        f"""
        const handle={{producerToken:'mic:source'}};
        let _micComposerProducerToken=handle;
        let _composerOwnershipTransition=null;
        const ta={{value:'destination private draft'}};
        const S={{pendingFiles:[]}};
        const window={{_micPendingSend:true}};
        let sends=0,attachments=0,toasts=0;
        class File{{constructor(_parts,name,options){{this.name=name;this.type=options.type;}}}}
        function _micProducerIsCurrent(value){{return value===handle;}}
        function _composerProducerOwnerState(){{
          return {{sid:'source',profile:'default',text:'source draft',visible:false}};
        }}
        function _composerAddFiles(_files,_sid,value){{if(value===handle)attachments++;}}
        function renderTray(){{}}
        function send(){{sends++;}}
        function showToast(){{toasts++;}}
        function t(value){{return value;}}
        {send_raw}
        _sendRawAudio({{type:'audio/webm'}},handle).then(()=>{{
          process.stdout.write(JSON.stringify({{
            sends,attachments,toasts,pendingSend:window._micPendingSend,
            visible:ta.value,
          }}));
        }});
        """
    )
    proc = _run_node_script(script, timeout=30)
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout) == {
        "sends": 0, "attachments": 1, "toasts": 0,
        "pendingSend": False, "visible": "destination private draft",
    }


def test_late_voice_mode_completion_retires_before_reading_destination_draft():
    node = shutil.which("node")
    if not node:
        pytest.skip("node is required for the browser behavior harness")
    start = BOOT_JS.index("function _voiceModeSend(){")
    end = BOOT_JS.index("\n\n  function _speakResponse", start)
    voice_send = BOOT_JS[start:end]
    script = textwrap.dedent(
        f"""
        const ta={{value:'destination private draft'}};
        const oldHandle={{producerToken:'voice:old'}};
        let _voiceComposerProducerToken=oldHandle;
        let _voiceModeActive=true;
        let _voiceModeState='listening';
        let _voiceModeThinkingSid=null;
        let _recognition={{abort(){{}}}};
        var _newSessionInFlight=null;
        const S={{session:{{session_id:'destination'}}}};
        let sends=0,restarts=0;
        function send(){{sends++;}}
        function _startListening(){{restarts++;_voiceModeState='listening';}}
        function _setState(value){{_voiceModeState=value;}}
        function _composerPendingText(){{return '';}}
        function _newSessionResultWasSuperseded(){{return false;}}
        function _composerSetText(){{}}
        function _composerProducerOwnerState(handle){{
          return handle===oldHandle
            ? {{sid:'source',profile:'default',text:'spoken prompt',visible:false}}
            : null;
        }}
        {voice_send}
        _voiceModeSend();
        process.stdout.write(JSON.stringify({{sends,restarts,state:_voiceModeState}}));
        """
    )
    proc = _run_node_script(script, timeout=30)
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout) == {
        "sends": 0, "restarts": 1, "state": "listening"
    }


def test_voice_mode_retires_pending_send_when_new_session_rejects():
    node = shutil.which("node")
    if not node:
        pytest.skip("node is required for the browser behavior harness")
    start = BOOT_JS.index("function _voiceModeSend(){")
    end = BOOT_JS.index("\n\n  function _speakResponse", start)
    voice_send = BOOT_JS[start:end]
    script = textwrap.dedent(
        f"""
        const handle={{producerToken:'voice:source',generation:1,ownerRole:'destination'}};
        let _voiceComposerProducerToken=handle;
        let _voiceModeActive=true;
        let _voiceModeState='listening';
        let _voiceModeThinkingSid=null;
        let _recognition={{abort(){{}}}};
        let rejectCreation;
        var _newSessionInFlight=new Promise((_resolve,reject)=>{{rejectCreation=reject;}});
        const S={{session:{{session_id:'source'}}}};
        let sends=0,restarts=0;
        function send(){{sends++;}}
        function _startListening(){{restarts++;_voiceModeState='listening';}}
        function _setState(value){{_voiceModeState=value;}}
        function _composerPendingText(){{return 'spoken prompt';}}
        function _newSessionResultWasSuperseded(){{return false;}}
        function _composerSetText(){{}}
        function _composerProducerOwnerState(){{
          return {{sid:null,profile:'default',text:'spoken prompt',visible:false}};
        }}
        {voice_send}
        _voiceModeSend();
        rejectCreation(new Error('create failed'));
        setTimeout(()=>process.stdout.write(JSON.stringify({{
          sends,restarts,state:_voiceModeState,thinking:_voiceModeThinkingSid,
        }})),0);
        """
    )
    proc = _run_node_script(script, timeout=30)
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout) == {
        "sends": 0, "restarts": 1, "state": "listening", "thinking": None,
    }
