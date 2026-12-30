import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { loadFunctions } from './qml-functions.mjs';

// The generated clone (plugin/generate.py --check keeps it equal to the fixtures and
// patches): Omarchy's pam-conversation change, then the clone's own features.
const service = readFileSync(new URL('../plugin/Service.qml', import.meta.url), 'utf8');
const view = readFileSync(new URL('../plugin/LockView.qml', import.meta.url), 'utf8');

// QML handlers as plain functions.
const passwordPamBlock = service.indexOf('id: passwordPam');
assert.ok(passwordPamBlock > 0);
const handlerSource = (service.slice(0, passwordPamBlock)
  + service.slice(passwordPamBlock)
    .replace('onCompleted: function(result) {', 'function passwordCompleted(result) {')
    .replace('onError: function(error) {', 'function passwordError(error) {'))
  .replace('onAwaitingResponseChanged:', 'function promptStateChanged()')
  .replace('onAuthenticatingPasswordChanged:', 'function authenticationStateChanged()')
  .replace(/(id: conversationIdleTimer[\s\S]*?)onTriggered:/, '$1function idlePromptTriggered()')
  .replace(/(id: heldMessage[\s\S]*?)onTriggered: \{/, '$1function heldTriggered() { var message = heldMessage.message;');

const FUNCTIONS = [
  'submitPassword', 'respondToPasswordPrompt', 'handlePasswordMessage', 'answerPrompt', 'clearPrompt',
  'clearConversation', 'cancelPasswordAttempt', 'handlePasswordFailure', 'beginPinRecovery',
  'currentPinRecovery', 'handlePinRecoveryLine', 'stopPinRecovery', 'escalatePinRecoveryStop',
  'finishPinRecovery', 'currentlyLocked', 'resetAuthenticationState', 'finishUnlock', 'promptStateChanged',
  'authenticationStateChanged', 'idlePromptTriggered', 'heldTriggered', 'passwordPamService',
  'passwordCompleted', 'passwordError', 'showConversationMessage', 'joinMessages', 'dropPasswordAttempt',
  'noteSleepRequested', 'eraseTyping', 'runBlank',
];

function stoppedTimer() {
  return { running: false, restart() { this.running = true; }, stop() { this.running = false; } };
}

// A locked lock service with a stand-in PamContext, held-message Timer and PIN helper factory.
function harness() {
  const state = {
    lockRequested: true,
    passwordPamConfigured: true,
    pinRecoveryAvailable: true,
    authenticatingPassword: false,
    enteredPassword: '',
    pendingPassword: '',
    awaitingResponse: false,
    promptMessage: '',
    responseVisible: false,
    conversationMessage: '',
    conversationError: false,
    conversationErrors: '',
    recoveryPromptVisible: false,
    typingErased: false,
    fingerprintPaused: false,
    pauseFingerprint() {},
    blankProcess: { running: false },
    pinRecovery: null,
    recoveringPIN: false,
    recoveryAttempt: 0,
    lastRecoveryResult: 'none',
    pinRecoverySignal: 15,
    recoveryBackoffMs: 0,
    recoveryRetryAtMs: 0,
    failureMessage: '',
    failedAttempts: 0,
    lockWarning: '',
    now: 1e6,
    unlocks: 0,
    sessionLock: { locked: true, secure: true },
    fingerprintPam: { active: false },
    pinRecoveryStopTimer: stoppedTimer(),
    conversationIdleTimer: stoppedTimer(),
    armBlankTimer() {},
    syncSessionLocked() {},
    PamResult: { Success: 0, Failed: 1 },
    I18n: { t() { return { arg(n) { return `failed ${n}`; } }; }, formatNumber(n) { return n; } },
    runWake() {},
    logEvent(event) { if (event === 'unlocked') state.unlocks++; },
  };
  state.root = state;
  state.Date = { now() { return state.now; } };
  for (const name of ['sessionLockStabilizeTimer', 'pendingSessionLockTimer', 'idleBlankTimer',
    'fingerprintRecheckTimer', 'fingerprintRetryTimer', 'fingerprintReachTimer', 'fingerprintResumeTimer']) {
    state[name] = stoppedTimer();
  }
  state.heldMessage = {
    running: false,
    starts: 0,
    message: '',
    restart() { this.running = true; this.starts++; },
    stop() { this.running = false; },
    triggered() { this.running = false; state.heldTriggered(); },
  };
  state.passwordPam = {
    active: false,
    responseRequired: false,
    responseVisible: false,
    message: '',
    messageIsError: false,
    replies: [],
    starts: 0,
    startResult: true,
    start() { this.starts++; this.active = this.startResult; return this.startResult; },
    respond(response) { this.replies.push(response); this.responseRequired = false; },
    // The worst case: an abort that still reports a result and an error.
    abort() { this.active = false; state.passwordCompleted(0); state.passwordError('aborted'); },
    say(message, error = false) {
      Object.assign(this, { message, messageIsError: error, responseRequired: false });
      state.handlePasswordMessage();
    },
    ask(message, visible = false) {
      Object.assign(this, { message, messageIsError: false, responseRequired: true, responseVisible: visible });
      state.handlePasswordMessage();
    },
    complete(result) { this.active = false; state.passwordCompleted(result); },
  };
  state.pinRecoveryFactory = {
    createObject(parent, properties) {
      return {
        ...properties,
        running: false,
        stdinEnabled: true,
        reportedSuccess: false,
        messageCount: 0,
        writes: [],
        signals: [],
        write(text) { this.writes.push(text); },
        signal(number) { this.signals.push(number); },
        destroy() { this.destroyed = true; },
        line(message) { state.handlePinRecoveryLine(this, this.attemptId, JSON.stringify(message)); },
        exit(code) {
          this.running = false;
          state.finishPinRecovery(this, this.attemptId, code);
        },
      };
    },
  };
  loadFunctions(handlerSource, FUNCTIONS, state);
  // QML change signals, through the real handlers.
  for (const [property, handler] of [['awaitingResponse', 'promptStateChanged'],
    ['authenticatingPassword', 'authenticationStateChanged']]) {
    let value = state[property];
    Object.defineProperty(state, property, {
      get() { return value; },
      set(next) { if (value !== next) { value = next; state[handler](); } },
    });
  }
  return state;
}

let s, pam, recovery;

// The typed PIN answers PAM's first secret prompt; what PAM says just before it
// ("use your PIN") is about that answer and never shows.
s = harness();
pam = s.passwordPam;
s.submitPassword('');
assert.equal(pam.starts, 0); // An empty field starts nothing.
s.submitPassword('dummy-pin');
assert.equal(pam.starts, 1);
pam.say('Use the Linux Hello PIN for this device.');
assert.equal(s.conversationMessage, '');
pam.ask('PIN: ');
assert.deepEqual(pam.replies, ['dummy-pin']);
assert.equal(s.heldMessage.running, false);
assert.equal(s.conversationMessage, '');
assert.equal(s.awaitingResponse, false);
pam.complete(0);
assert.equal(s.unlocks, 1);

// A first Entra sign-in: once a held message shows, the typed password expires, so
// it can never be sent as the new PIN.
s = harness();
pam = s.passwordPam;
s.submitPassword('dummy-password');
pam.say('Open your Authenticator app, and enter the number 76.');
assert.equal(s.conversationMessage, '');
s.heldMessage.triggered();
assert.equal(s.conversationMessage, 'Open your Authenticator app, and enter the number 76.');
assert.equal(s.pendingPassword, '');
pam.say('Set up a PIN');
pam.ask('New PIN: ');
assert.deepEqual(pam.replies, []);
assert.equal(s.awaitingResponse, true);
assert.equal(s.promptMessage, 'New PIN:');
assert.equal(s.responseVisible, false);
assert.equal(s.conversationMessage, 'Open your Authenticator app, and enter the number 76.\nSet up a PIN');
s.submitPassword('dummy-new-pin');
assert.equal(s.conversationMessage, ''); // An answer clears what led up to it.
s.submitPassword('must-not-replay'); // Quickshell keeps responseRequired until PAM moves on.
assert.deepEqual(pam.replies, ['dummy-new-pin']);
pam.ask('Confirm PIN: ');
s.submitPassword('dummy-new-pin');
assert.deepEqual(pam.replies, ['dummy-new-pin', 'dummy-new-pin']);
pam.complete(0);
assert.equal(s.unlocks, 1);

// A held message shows before a prompt the password doesn't answer; a visible prompt
// is answered in the clear, an empty answer included.
s = harness();
pam = s.passwordPam;
s.submitPassword('dummy-password');
pam.say('Number: 76');
pam.ask('Continue? ', true);
assert.equal(s.conversationMessage, 'Number: 76');
assert.equal(s.responseVisible, true);
s.submitPassword('');
assert.deepEqual(pam.replies, ['']);

// Password, then a one-time code asked in the field.
s = harness();
pam = s.passwordPam;
s.submitPassword('dummy-password');
pam.ask('Password: ');
pam.ask('One-time code: ');
assert.equal(s.awaitingResponse, true);
assert.equal(s.promptMessage, 'One-time code:');
s.submitPassword('424242');
assert.deepEqual(pam.replies, ['dummy-password', '424242']);
assert.equal(s.awaitingResponse, false);

// Errors show at once; a failure keeps what PAM said was wrong, drops the rest, counts.
s = harness();
pam = s.passwordPam;
s.submitPassword('dummy-password');
pam.say('Your account is locked.', true);
assert.equal(s.conversationMessage, 'Your account is locked.');
assert.equal(s.conversationError, true);
pam.complete(1);
assert.equal(s.conversationMessage, 'Your account is locked.');
assert.equal(s.failedAttempts, 1);
assert.equal(s.unlocks, 0);
// An error that shows expires the typed password, as a held message does: the next
// secret prompt (a new PIN, say) is asked in the field. A held message is dropped.
s = harness();
pam = s.passwordPam;
s.submitPassword('dummy-pin');
pam.say('Use the Linux Hello PIN for this device.');
pam.say('The PIN is no longer valid.', true);
assert.equal(s.heldMessage.running, false);
assert.equal(s.pendingPassword, '');
assert.equal(s.conversationMessage, 'The PIN is no longer valid.');
pam.ask('New PIN: ');
assert.deepEqual(pam.replies, []);
assert.equal(s.awaitingResponse, true);
assert.equal(s.promptMessage, 'New PIN:');
s = harness();
pam = s.passwordPam;
s.submitPassword('dummy-password');
pam.ask('Password: ');
pam.say('Approve the sign-in on your phone.');
pam.complete(1);
assert.equal(s.conversationMessage, '');
assert.equal(s.failedAttempts, 1);

// What PAM says in a row shows together: Himmelblau warns that another wrong PIN will
// reset it, in ordinary text, just before it asks again. Said twice running, it shows once.
s = harness();
pam = s.passwordPam;
s.submitPassword('dummy-pin');
pam.ask('PIN: ');
pam.say('Failed to authenticate with Hello PIN. One more failed attempt will reset your Linux Hello PIN.\n');
pam.say('Use the Linux Hello PIN for this device.');
pam.say('Use the Linux Hello PIN for this device.');
pam.ask('PIN: ');
assert.equal(s.conversationMessage, 'Failed to authenticate with Hello PIN. One more failed attempt will reset your Linux Hello PIN.\nUse the Linux Hello PIN for this device.');
assert.equal(s.conversationError, false);
// An error replaces what PAM said on the way, and more text goes under it.
pam.say('Incorrect PIN.', true);
pam.say('It is blocked.', true);
assert.equal(s.conversationMessage, 'Incorrect PIN.\nIt is blocked.');
assert.equal(s.conversationError, true);
pam.say('Use the Linux Hello PIN for this device.');
pam.ask('PIN: ');
assert.equal(s.conversationMessage, 'Incorrect PIN.\nIt is blocked.\nUse the Linux Hello PIN for this device.');
// A failure keeps only what PAM said was wrong since the last answer.
s.submitPassword('dummy-pin');
assert.equal(s.conversationMessage, '');
pam.say('Incorrect PIN.', true);
pam.say('Asking the server.');
pam.complete(1);
assert.equal(s.conversationMessage, 'Incorrect PIN.');
assert.equal(s.conversationError, true);
s.submitPassword('dummy-pin');
assert.equal(s.conversationMessage, '');
pam.complete(1);
assert.equal(s.conversationMessage, '');
assert.equal(s.conversationError, false);

// Messages held back together show together, a quarter of a second after the first:
// each new one must not keep the typed password waiting longer.
s = harness();
pam = s.passwordPam;
s.submitPassword('dummy-password');
pam.say('Open your Authenticator app.');
pam.say('Number: 76');
assert.equal(s.heldMessage.starts, 1);
s.heldMessage.triggered();
assert.equal(s.conversationMessage, 'Open your Authenticator app.\nNumber: 76');
assert.equal(s.pendingPassword, '');

// However a sign-in ends, what PAM said on the way doesn't stay for the next person.
for (const end of [
  () => s.cancelPasswordAttempt(),
  () => s.idlePromptTriggered(),
  () => s.noteSleepRequested(),
  () => s.finishUnlock(),
  () => pam.complete(1),
]) {
  s = harness();
  pam = s.passwordPam;
  s.submitPassword('dummy-password');
  pam.ask('Password: ');
  pam.say('Your setup key is ABCD.');
  pam.ask('One-time code: ', true);
  s.enteredPassword = 'half-typed';
  end();
  assert.equal(s.authenticatingPassword, false);
  assert.equal(s.awaitingResponse, false);
  assert.equal(s.promptMessage, '');
  assert.ok(['', 'Sign-in stopped while you were away. Start it again.'].includes(s.conversationMessage));
  assert.equal(s.enteredPassword, '');
}

// Suspending drops a sign-in left at a prompt, whether or not the display is off, and
// counts no failure. One that waits on PAM goes on.
for (const paused of [false, true]) {
  s = harness();
  pam = s.passwordPam;
  s.fingerprintPaused = paused;
  s.submitPassword('dummy-password');
  pam.ask('Password: ');
  s.noteSleepRequested();
  assert.equal(pam.active, true);
  pam.ask('New PIN: ');
  s.noteSleepRequested();
  assert.equal(pam.active, false);
  assert.equal(s.failedAttempts, 0);
  assert.equal(s.unlocks, 0);
}

// Once the display blanks, a visible prompt is typed hidden: whoever comes back may
// type a password before it lights up.
s = harness();
pam = s.passwordPam;
s.submitPassword('dummy-password');
pam.ask('One-time code: ', true);
assert.equal(s.responseVisible, true);
s.runBlank();
assert.equal(s.responseVisible, false);
assert.equal(s.awaitingResponse, true);
s.submitPassword('424242');
assert.deepEqual(pam.replies, ['424242']);

// Escape while PAM works drops the attempt: no failure, no message, and a late
// success from the aborted attempt never unlocks.
s = harness();
pam = s.passwordPam;
s.submitPassword('dummy-password');
pam.ask('Password: ');
pam.say('Approve the sign-in on your phone.');
s.cancelPasswordAttempt();
assert.equal(s.authenticatingPassword, false);
assert.equal(pam.active, false);
assert.equal(s.failedAttempts, 0);
assert.equal(s.conversationMessage, '');
pam.complete(0);
assert.equal(s.unlocks, 0);
s.submitPassword('dummy-pin');
pam.ask('PIN: ');
pam.complete(0);
assert.equal(s.unlocks, 1);

// Fingerprint success while a password attempt waits: one unlock, no failure.
s = harness();
pam = s.passwordPam;
s.submitPassword('dummy-password');
pam.ask('Password: ');
pam.ask('One-time code: ');
s.finishUnlock();
assert.equal(s.unlocks, 1);
assert.equal(s.failedAttempts, 0);
assert.equal(s.awaitingResponse, false);
pam.complete(0);
assert.equal(s.unlocks, 1);

// A PAM start failure counts as a failure and never unlocks.
s = harness();
s.passwordPam.startResult = false;
s.submitPassword('dummy-password');
assert.equal(s.failedAttempts, 1);
assert.equal(s.authenticatingPassword, false);
assert.equal(s.unlocks, 0);

// PAM's service: the companion's, or Omarchy's when setup hasn't run.
s = harness();
assert.equal(s.passwordPamService(), 'omarchy-himmelblau-lock-password');
s.passwordPamConfigured = false;
assert.equal(s.passwordPamService(), 'omarchy-lock-password');

// PIN change: each prompt answered once in the field; success never unlocks.
s = harness();
s.beginPinRecovery();
recovery = s.pinRecovery;
assert.equal(s.authenticatingPassword, true);
recovery.running = true;
recovery.line({ type: 'prompt', visible: false, text: 'New PIN:' });
assert.equal(s.promptMessage, 'New PIN:');
s.submitPassword('dummy-new');
s.submitPassword('no replay');
assert.equal(recovery.writes.length, 1);
recovery.line({ type: 'prompt', visible: false, text: 'Confirm PIN:' });
s.submitPassword(''); // A stray Enter on a hidden prompt is not a PIN.
assert.equal(recovery.writes.length, 1);
s.submitPassword('dummy-new');
assert.deepEqual(recovery.writes, ['response dummy-new\n', 'response dummy-new\n']);
recovery.line({ type: 'info', text: 'Authenticator number 42' });
assert.equal(s.conversationMessage, 'Authenticator number 42');
recovery.line({ type: 'prompt', visible: true, text: 'One-time code:' });
assert.equal(s.responseVisible, true);
s.submitPassword('dummy-otp');
assert.equal(s.passwordPam.starts, 0);
recovery.line({ type: 'result', success: true });
recovery.exit(0);
assert.equal(s.lastRecoveryResult, 'success');
assert.equal(s.lockRequested, true);
assert.equal(s.unlocks, 0);
assert.match(s.conversationMessage, /PIN updated/);
s.submitPassword('dummy-new');
assert.equal(s.conversationMessage, '');
s.passwordPam.ask('PIN: ');
s.passwordPam.complete(0);
assert.equal(s.unlocks, 1);

// A PIN change keeps what PAM says readable too: together, until the next answer, and
// why it failed stays with the failure.
s = harness();
s.beginPinRecovery();
recovery = s.pinRecovery;
recovery.running = true;
recovery.line({ type: 'error', text: 'That PIN is too simple.' });
recovery.line({ type: 'info', text: 'Use at least six digits.' });
recovery.line({ type: 'prompt', visible: false, text: 'New PIN:' });
assert.equal(s.conversationMessage, 'That PIN is too simple.\nUse at least six digits.');
s.submitPassword('dummy-new');
assert.equal(s.conversationMessage, '');
recovery.line({ type: 'error', text: 'The server refused it.' });
recovery.line({ type: 'info', text: 'Stopping.' });
recovery.line({ type: 'result', success: false });
recovery.exit(1);
assert.equal(s.conversationMessage, 'The server refused it.\nPIN change failed; sign in to check or retry recovery.');
assert.equal(s.conversationError, true);
// Himmelblau says why as ordinary text (a security key that failed); that stays as well.
s = harness();
s.beginPinRecovery();
recovery = s.pinRecovery;
recovery.running = true;
recovery.line({ type: 'info', text: 'Entra Id Fido authentication failed.' });
recovery.line({ type: 'result', success: false });
recovery.exit(1);
assert.equal(s.conversationMessage, 'Entra Id Fido authentication failed.\nPIN change failed; sign in to check or retry recovery.');
assert.equal(s.conversationError, true);
// None of it comes back with the next sign-in's failure.
s.submitPassword('dummy-pin');
s.passwordPam.complete(1);
assert.equal(s.conversationMessage, '');

// A sign-in dropped at a prompt says so, or the rest of a code would be typed as a PIN.
for (const blankFirst of [false, true]) {
  s = harness();
  s.submitPassword('dummy-pin');
  s.passwordPam.ask('PIN: ');
  s.passwordPam.ask('Code: ', true);
  s.enteredPassword = '42';
  if (blankFirst) s.runBlank();
  s.noteSleepRequested();
  assert.equal(s.enteredPassword, '');
  assert.equal(s.awaitingResponse, false);
  assert.equal(s.conversationMessage, 'Sign-in stopped while you were away. Start it again.');
}

// Suspending stops a PIN change, at a prompt or before it: whoever wakes the machine
// must not be asked for the new PIN.
for (const line of [{ type: 'prompt', visible: false, text: 'New PIN:' }, { type: 'info', text: 'Number: 42' }]) {
  s = harness();
  s.beginPinRecovery();
  recovery = s.pinRecovery;
  recovery.running = true;
  recovery.line(line);
  s.enteredPassword = 'half-typed';
  s.noteSleepRequested();
  assert.equal(s.lastRecoveryResult, 'cancelled');
  assert.equal(recovery.stdinEnabled, false);
  assert.equal(s.awaitingResponse, false);
  assert.equal(s.enteredPassword, '');
  assert.match(s.conversationMessage, /^PIN change stopped/);
  recovery.line({ type: 'prompt', visible: false, text: 'New PIN:' });
  assert.equal(s.awaitingResponse, false);
  s.submitPassword('dummy-new');
  assert.deepEqual(recovery.writes, []);
}

// What was typed but not sent goes when the display blanks or the machine sleeps, so
// Enter alone can't unlock for whoever comes next, before any prompt or at one.
for (const leave of ['runBlank', 'noteSleepRequested']) {
  s = harness();
  s.enteredPassword = 'dummy-pin';
  s[leave]();
  assert.equal(s.enteredPassword, '');
  // Whoever goes on typing the rest of it is told, until they send something.
  assert.equal(s.conversationMessage, 'Cleared when the display turned off. Type it again from the start.');
  s.submitPassword(s.enteredPassword);
  assert.equal(s.passwordPam.starts, 0);
}
// The Enter meant for the erased text isn't an empty answer; the prompt still takes one.
s = harness();
s.runBlank();
assert.equal(s.conversationMessage, ''); // Nothing typed, nothing to say.
s.submitPassword('dummy-pin');
s.passwordPam.ask('PIN: ');
s.passwordPam.say('Number: 76');
s.heldMessage.running && s.heldMessage.triggered();
s.passwordPam.ask('Code: ', true);
s.enteredPassword = '4242';
s.runBlank();
s.runBlank(); // Blanking again changes nothing.
s.enteredPassword = '42';
s.runBlank(); // Nor does erasing again say it twice.
assert.equal(s.conversationMessage, 'Cleared when the display turned off. Type it again from the start.\nNumber: 76');
assert.equal(s.enteredPassword, '');
assert.equal(s.awaitingResponse, true);
s.submitPassword('');
assert.deepEqual(s.passwordPam.replies, ['dummy-pin']);
s.submitPassword('');
assert.deepEqual(s.passwordPam.replies, ['dummy-pin', '']);
// A prompt that comes later takes Enter alone at once.
s.passwordPam.ask('Code: ', true);
s.enteredPassword = '4242';
s.runBlank();
s.submitPassword('4242');
s.passwordPam.ask('Touch your key, then press Enter');
s.submitPassword('');
assert.deepEqual(s.passwordPam.replies, ['dummy-pin', '', '4242', '']);

// Enter alone answers a visible prompt, also once a blank has hidden the typing.
s = harness();
s.beginPinRecovery();
recovery = s.pinRecovery;
recovery.running = true;
recovery.line({ type: 'prompt', visible: true, text: 'Press Enter to continue' });
s.runBlank();
assert.equal(s.responseVisible, false);
s.submitPassword('');
assert.deepEqual(recovery.writes, ['response \n']);

// Cancel closes the helper's stdin, then SIGTERM, then SIGKILL; the process is kept
// until it exits, so no password attempt or second reset can overlap it.
s = harness();
s.beginPinRecovery();
recovery = s.pinRecovery;
recovery.running = true;
recovery.line({ type: 'prompt', visible: false, text: 'New PIN:' });
s.cancelPasswordAttempt();
assert.equal(s.lastRecoveryResult, 'cancelled');
assert.equal(recovery.stdinEnabled, false);
assert.deepEqual(recovery.signals, []);
assert.equal(s.pinRecoveryStopTimer.running, true);
s.escalatePinRecoveryStop();
s.cancelPasswordAttempt(); // A second Esc must not restart the escalation.
s.escalatePinRecoveryStop();
assert.deepEqual(recovery.signals, [15, 9]);
s.submitPassword('dummy-pin');
s.beginPinRecovery();
assert.equal(s.passwordPam.starts, 0);
assert.equal(s.pinRecovery, recovery);
recovery.line({ type: 'result', success: true });
recovery.exit(0);
assert.equal(s.lastRecoveryResult, 'cancelled');
assert.equal(s.unlocks, 0);
assert.equal(s.pinRecoveryStopTimer.running, false);
s.submitPassword('dummy-pin');
assert.equal(s.passwordPam.starts, 1);

// Once the helper has said how it ended, a suspend, Esc or timeout can't turn that into a
// cancelled one. It is stopped if it doesn't exit, and then counts as failed.
for (const end of ['noteSleepRequested', 'cancelPasswordAttempt']) {
  s = harness();
  s.beginPinRecovery();
  recovery = s.pinRecovery;
  recovery.running = true;
  recovery.line({ type: 'result', success: true });
  assert.equal(s.pinRecoveryStopTimer.running, true);
  s[end]();
  recovery.exit(0);
  assert.equal(s.lastRecoveryResult, 'success');
  assert.match(s.conversationMessage, /PIN updated/);
  assert.equal(s.recoveryBackoffMs, 0);
  assert.equal(s.pinRecoveryStopTimer.running, false);
}
// Nor can an unlock (a fingerprint); its message and clean-up stay out of the next lock.
for (const [success, result] of [[true, 'success'], [false, 'failed']]) {
  s = harness();
  s.beginPinRecovery();
  recovery = s.pinRecovery;
  recovery.running = true;
  recovery.line({ type: 'result', success });
  s.finishUnlock();
  s.lockRequested = true;
  s.resetAuthenticationState();
  s.enteredPassword = 'new-attempt';
  recovery.exit(success ? 0 : 1);
  assert.equal(s.lastRecoveryResult, result);
  assert.equal(s.enteredPassword, 'new-attempt');
  assert.equal(s.conversationMessage, '');
  assert.equal(s.recoveryBackoffMs, 0);
  assert.equal(s.pinRecovery, null);
  s.submitPassword('dummy-pin');
  assert.equal(s.passwordPam.starts, 1);
}
s = harness();
s.beginPinRecovery();
recovery = s.pinRecovery;
recovery.running = true;
recovery.line({ type: 'result', success: true });
s.escalatePinRecoveryStop();
s.escalatePinRecoveryStop();
assert.deepEqual(recovery.signals, [15, 9]);
recovery.exit(9);
assert.equal(s.lastRecoveryResult, 'failed');
assert.equal(s.authenticatingPassword, false);

// However a PIN change ends, half-typed text never stays in the field for the next sign-in.
for (const end of [
  () => s.cancelPasswordAttempt(),
  () => s.idlePromptTriggered(),
  () => recovery.line({ type: 'prompt' }),
  () => {},
]) {
  s = harness();
  s.beginPinRecovery();
  recovery = s.pinRecovery;
  recovery.running = true;
  recovery.line({ type: 'prompt', visible: false, text: 'New PIN:' });
  s.enteredPassword = 'half-typed';
  end();
  recovery.exit(1);
  assert.equal(s.pinRecovery, null);
  assert.equal(s.enteredPassword, '');
}
// Cleared at the stop, not only once the helper has exited.
s = harness();
s.beginPinRecovery();
recovery = s.pinRecovery;
recovery.running = true;
recovery.line({ type: 'prompt', visible: false, text: 'New PIN:' });
s.enteredPassword = 'half-typed';
s.cancelPasswordAttempt();
assert.equal(s.enteredPassword, '');

// A stopped helper that exits after an unlock and a new lock leaves the new attempt's text alone.
s = harness();
s.beginPinRecovery();
recovery = s.pinRecovery;
recovery.running = true;
recovery.line({ type: 'prompt', visible: false, text: 'New PIN:' });
s.finishUnlock();
s.lockRequested = true;
s.resetAuthenticationState();
s.enteredPassword = 'new-attempt';
recovery.exit(1);
assert.equal(s.enteredPassword, 'new-attempt');
assert.equal(s.pinRecovery, null);
// Nor does it hold up a PIN change in the new lock: the unlock cleared the wait.
assert.equal(s.recoveryBackoffMs, 0);
s.beginPinRecovery();
assert.notEqual(s.pinRecovery, null);
// Locked again without an unlock, the wait stays.
s = harness();
s.beginPinRecovery();
recovery = s.pinRecovery;
recovery.running = true;
s.noteSleepRequested();
recovery.exit(1);
assert.equal(s.recoveryBackoffMs, 30000);

// The helper sends at most 256 messages; its result line is not one of them.
s = harness();
s.beginPinRecovery();
recovery = s.pinRecovery;
for (let i = 0; i < 256; i++) recovery.line({ type: 'info', text: `step ${i}` });
assert.equal(s.conversationMessage, Array.from({ length: 60 }, (_, i) => `step ${196 + i}`).join('\n')); // The last 60 lines.
recovery.line({ type: 'result', success: true });
recovery.exit(0);
assert.equal(s.lastRecoveryResult, 'success');
s = harness();
s.beginPinRecovery();
recovery = s.pinRecovery;
recovery.running = true;
for (let i = 0; i < 257; i++) recovery.line({ type: 'info', text: 'x' });
assert.equal(s.lastRecoveryResult, 'failed');
assert.equal(recovery.stdinEnabled, false);

// Failed or cancelled PIN changes back off 30 s, doubling to 15 min.
s = harness();
const waits = [];
for (let i = 0; i < 7; i++) {
  s.beginPinRecovery();
  recovery = s.pinRecovery;
  recovery.running = true;
  if (i % 2) s.cancelPasswordAttempt();
  recovery.exit(1);
  waits.push(s.recoveryBackoffMs);
  s.now += s.recoveryBackoffMs - 1000;
  s.beginPinRecovery();
  assert.equal(s.pinRecovery, null);
  assert.match(s.failureMessage, /again in 1 s/);
  s.now += 1000;
}
assert.deepEqual(waits, [30000, 60000, 120000, 240000, 480000, 900000, 900000]);
s.now -= 900000;
s.beginPinRecovery();
assert.match(s.failureMessage, /again in 15 min/);
// Success or an unlock clears it.
s.now += 900000;
s.beginPinRecovery();
recovery = s.pinRecovery;
recovery.line({ type: 'result', success: true });
recovery.exit(0);
assert.equal(s.recoveryBackoffMs, 0);
s.beginPinRecovery();
s.pinRecovery.exit(1);
s.lockWarning = 'Lock setup check failed.';
s.finishUnlock();
assert.equal(s.recoveryRetryAtMs, 0);
assert.equal(s.lockWarning, '');
s.lockRequested = true;
s.beginPinRecovery();
assert.notEqual(s.pinRecovery, null);

// Invalid helper output fails closed.
s = harness();
s.beginPinRecovery();
recovery = s.pinRecovery;
recovery.running = true;
s.handlePinRecoveryLine(recovery, recovery.attemptId, 'bad-json');
assert.equal(recovery.stdinEnabled, false);
assert.equal(s.lastRecoveryResult, 'failed');
recovery.exit(1);
assert.equal(s.unlocks, 0);

// A missing PIN helper is a bounded error; normal sign-in still works.
s = harness();
s.pinRecoveryAvailable = false;
s.beginPinRecovery();
assert.equal(s.pinRecovery, null);
assert.equal(s.lastRecoveryResult, 'failed');
assert.match(s.failureMessage, /helper unavailable/);
s.submitPassword('dummy');
s.passwordPam.ask('PIN: ');
s.passwordPam.complete(0);
assert.equal(s.unlocks, 1);

// Only an unanswered prompt arms the 60 s timeout. A silent MFA wait is never
// cancelled, even by a stale timer event after the answer.
s = harness();
pam = s.passwordPam;
s.submitPassword('dummy-password');
assert.equal(s.conversationIdleTimer.running, false);
pam.ask('Password: '); // Answered by the typed password.
assert.equal(s.conversationIdleTimer.running, false);
s.idlePromptTriggered();
assert.equal(s.authenticatingPassword, true);
pam.ask('One-time code: ');
assert.equal(s.conversationIdleTimer.running, true);
s.submitPassword('424242');
assert.equal(s.conversationIdleTimer.running, false);
s.idlePromptTriggered();
assert.equal(s.authenticatingPassword, true);
pam.ask('Second code: ');
s.idlePromptTriggered(); // The timer's expiry while the prompt waits.
assert.equal(s.authenticatingPassword, false);
assert.equal(s.failedAttempts, 0);
assert.equal(s.unlocks, 0);
assert.equal(s.conversationIdleTimer.running, false);

// Activity refreshes the timeout only while a prompt waits.
const wake = loadFunctions(service, ['runWake'], {
  wakeProcess: { running: true },
  lockRequested: true,
  authenticatingPassword: true,
  awaitingResponse: false,
  conversationIdleTimer: stoppedTimer(),
  fingerprintPaused: false,
  armBlankTimer() {},
  resumeFingerprint() {},
  nudgeFingerprint() {},
});
wake.runWake();
assert.equal(wake.conversationIdleTimer.running, false);
wake.awaitingResponse = true;
wake.runWake();
assert.equal(wake.conversationIdleTimer.running, true);
wake.conversationIdleTimer.stop();
wake.authenticatingPassword = false;
wake.runWake();
assert.equal(wake.conversationIdleTimer.running, false);

// Only a missing PAM file refuses a lock, and it says so; the setup check
// runs after locking and never blocks it.
function lockHarness(pamConfigured, stockPamConfigured = false) {
  const state = {
    passwordPamConfigured: pamConfigured,
    stockPasswordPamConfigured: stockPamConfigured,
    get lockPamAvailable() { return this.passwordPamConfigured || this.stockPasswordPamConfigured; },
    lockRequested: false,
    lockWarning: 'stale',
    events: [],
    resets: 0,
    lockRefusedNotice: { running: false },
    lockPreflight: { running: false },
    lockPreflightTimeout: stoppedTimer(),
    pinHelperCheck: { running: false },
    Qt: { callLater() {} },
    logEvent(event) { state.events.push(event); },
    resetAuthenticationState() { state.resets++; },
    armBlankTimer() {},
    queueSessionLock() {},
    refreshBackground() {},
    refreshFingerprintStatus() {},
  };
  state.root = state;
  return loadFunctions(service, ['refuseLock', 'checkLockSetup', 'warnLockSetup', 'passwordPamService', 'beginLock'], state);
}
let lock = lockHarness(false);
assert.equal(lock.beginLock(), false);
assert.equal(lock.lockRequested, false);
assert.equal(lock.resets, 0);
assert.equal(lock.lockRefusedNotice.running, true);
assert.deepEqual(lock.events, ['lock-denied: missing-pam']);
assert.equal(lock.lockPreflight.running, false);
lock = lockHarness(true);
assert.equal(lock.beginLock(), true);
assert.equal(lock.lockRequested, true);
assert.equal(lock.resets, 1);
assert.equal(lock.lockPreflight.running, true);
assert.equal(lock.lockPreflightTimeout.running, true);
assert.equal(lock.pinHelperCheck.running, true);
assert.equal(lock.lockWarning, '');
assert.equal(lock.lockRefusedNotice.running, false);
// Without the work service, the stock service still locks, and the lock says why.
lock = lockHarness(false, true);
assert.equal(lock.beginLock(), true);
assert.equal(lock.lockRequested, true);
assert.equal(lock.lockRefusedNotice.running, false);
assert.equal(lock.passwordPamService(), 'omarchy-lock-password');
assert.match(lock.lockWarning, /accepts only a local password/);
lock.warnLockSetup();
assert.match(lock.lockWarning, /accepts only a local password/);
// With the work service present, it is always the one used.
lock = lockHarness(true, true);
assert.equal(lock.passwordPamService(), 'omarchy-himmelblau-lock-password');
lock.beginLock();
lock.warnLockSetup();
assert.match(lock.lockWarning, /Lock setup check failed/);
// Neither service: refuse, as stock Omarchy does.
lock = lockHarness(false, false);
assert.equal(lock.beginLock(), false);
assert.equal(lock.lockRefusedNotice.running, true);
// A check still running from the last lock does not keep its old warning.
lock = lockHarness(true);
lock.lockPreflight.running = true;
lock.checkLockSetup();
assert.equal(lock.lockWarning, '');
assert.equal(lock.lockPreflightTimeout.running, false);

// The field's keys (LockView.qml). Qt sends a held key as a release and a fresh press at
// once, over and over: a held Enter submits once, and the next one submits again.
const Qt = { Key_Return: 1, Key_Enter: 2, Key_Backspace: 3, Key_Delete: 4, Key_R: 5, Key_U: 6, Key_Escape: 7, Key_A: 8, Key_Z: 9, ControlModifier: 1 };
function keys() {
  const state = {
    Qt,
    StandardKey: { Undo: 'undo', Redo: 'redo' },
    now: 1000,
    enterReleasedAtMs: 0,
    authenticatingPassword: true,
    accepts: 0,
    recoveries: 0,
    passwordInput: { text: '' },
    wakeRequested() {},
    passwordTextEdited() {},
    recoveryRequested() { state.recoveries++; },
    cancelRequested() {},
  };
  state.root = state;
  state.Date = { now() { return state.now; } };
  loadFunctions(view.replace('Keys.onPressed: function(event) {', 'function pressed(event) {')
    .replace('Keys.onReleased: function(event) {', 'function released(event) {'),
  ['dropsAutoRepeat', 'isEnter', 'enterHeld', 'latestLines', 'pressed', 'released'], state);
  // Whether the key reaches the field, where Enter submits.
  state.press = (key, { isAutoRepeat = false, modifiers = 0, shortcut = '' } = {}) => {
    const event = { key, modifiers, isAutoRepeat, accepted: false, matches: (name) => name === shortcut };
    state.pressed(event);
    return !event.accepted;
  };
  return state;
}
let k = keys();
assert.equal(k.press(Qt.Key_Return), true);
for (let i = 0; i < 30; i++) {
  k.now += 40;
  k.released({ key: Qt.Key_Return });
  assert.equal(k.press(Qt.Key_Return), false);
}
assert.equal(k.press(Qt.Key_Return, { isAutoRepeat: true }), false);
k.released({ key: Qt.Key_Return });
k.now += 60;
assert.equal(k.press(Qt.Key_Return), true);
k.released({ key: Qt.Key_Return });
assert.equal(k.press(Qt.Key_A), true); // Only Enter is told apart by its release.
// Undo could bring back a secret erased at one prompt in the clear at the next.
assert.equal(k.press(Qt.Key_Z, { modifiers: 1, shortcut: 'undo' }), false);
assert.equal(k.press(Qt.Key_Z, { modifiers: 1, shortcut: 'redo' }), false);
assert.equal(k.press(Qt.Key_R, { modifiers: 1 }), false);
assert.equal(k.recoveries, 1);
// Under the field: a prompt that doesn't fit in it, then the latest lines there is room for.
assert.equal(k.latestLines('', 'Number: 76\nWaiting', 2, 20), 'Number: 76\nWaiting');
assert.equal(k.latestLines('Code:', 'a\nthis one takes two rows\nkey', 4, 20), 'Code:\nthis one takes two rows\nkey');
// Short of room, the latest line (a number to match) comes before the prompt, whose last
// line the field shows anyway.
assert.equal(k.latestLines('Code:', 'a\nb', 1, 20), 'b');
assert.equal(k.latestLines('Setup key: 1\nCode:', 'a\nb', 2, 20), 'Code:\nb');
assert.equal(k.latestLines('Setup key: 1\nCode:', '', 1, 20), 'Setup key: 1\nCode:');
// A word that doesn't fit goes to the next row whole: 38 characters in three rows of 20.
assert.equal(k.latestLines('Approve for ContosoInternational using', 'Number: 76', 3, 20), 'Number: 76');
assert.equal(k.latestLines('Approve for ContosoInternational using', 'Number: 76', 4, 20), 'Approve for ContosoInternational using\nNumber: 76');
assert.equal(k.latestLines('x'.repeat(41), 'Number: 76', 3, 20), 'Number: 76'); // Too long for any row.
assert.equal(k.latestLines('x'.repeat(41), 'Number: 76', 4, 20), `${'x'.repeat(41)}\nNumber: 76`);
// A screen that has no width yet must not hang the lock.
for (const columns of [0, -8, 0.5, NaN]) assert.match(k.latestLines('Code:', 'Number: 76', 3, columns), /Number: 76$/);

// Contracts with the companion, with PamContext and with the PAM text rendering.
assert.match(service, /path: "\/etc\/pam.d\/omarchy-himmelblau-lock-password"/);
assert.match(service, /path: "\/etc\/pam.d\/omarchy-lock-password"/);
assert.match(service, /config: root\.passwordPamService\(\)/);
assert.match(service, /command: \["\/usr\/bin\/omarchy-himmelblau", "locker-preflight"\]/);
assert.match(service, /command: \["\/usr\/lib\/omarchy-himmelblau\/pin-change"\]/);
// Only onPamMessage handles prompts: onResponseRequiredChanged too answers the first one twice.
assert.match(service, /onPamMessage: root\.handlePasswordMessage\(\)/);
assert.doesNotMatch(service, /onResponseRequiredChanged/);
assert.ok(view.includes('textFormat: Text.PlainText'));
assert.ok(view.includes('echoMode: root.masked ? TextInput.Password : TextInput.Normal'));
assert.ok(view.includes('event.key === Qt.Key_R'));
assert.ok(view.includes('readOnly: !root.answering'));

console.log('PASS: lock PAM conversations, PIN change, cancel/stop, backoff, suspend, held Enter, lock refusal and setup check');
