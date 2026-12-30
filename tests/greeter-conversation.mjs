import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { loadFunctions } from './qml-functions.mjs';

// The companion's login screen (login/generate.py --check keeps it equal to the pinned
// fixtures and assets/login-screen.patch), against a stand-in Greetd: what it sends
// greetd for each thing PAM says or asks.
const greeter = readFileSync(new URL('../login/ui/greeter.qml', import.meta.url), 'utf8');
const source = greeter.replace(/(id: held\b[\s\S]*?)onTriggered: \{/,
  '$1function heldTriggered() { var message = held.message;');
assert.notEqual(source, greeter);

const FUNCTIONS = ['dismiss', 'submit', 'restart', 'remembered', 'remember', 'cancel', 'refuse', 'onAuthMessage', 'onReadyToLaunch',
  'onAuthFailure', 'onError', 'heldTriggered'];
const GreetdState = { Inactive: 0, Authenticating: 1, ReadyToLaunch: 2, Launching: 3, Launched: 4 };

// The login screen as it starts: for a named user (OMARCHY_GREETER_USER), or asking
// for one (--ask-user), with what the last sign-in saved (lastUserPath).
function harness(namedUser = '', saved = '') {
  const state = {
    namedUser,
    lastUserPath: '/var/lib/omarchy-himmelblau-login/last-user',
    user: namedUser,
    session: ['/usr/share/omarchy/default/splash/login-session'],
    phase: 'password',
    progress: 0,
    pending: '',
    step: namedUser === '' ? 'user' : 'password',
    prompt: namedUser === '' ? 'Username' : '',
    echo: namedUser === '',
    message: '',
    messageIsError: false,
    GreetdState,
    console: { warn() {} },
    password: {
      text: '',
      failed: false,
      take() { const text = this.text; this.text = ''; return text; },
      clear() { this.text = ''; },
    },
    fakeProgress: { running: false, restart() { this.running = true; }, stop() { this.running = false; } },
  };
  state.root = state;
  state.lastUser = {
    content: saved,
    saves: [],
    text() { return this.content; },
    // Before the session launches, which ends the login screen.
    setText(text) {
      assert.equal(state.Greetd.launches.length, 0);
      this.saves.push(text);
      this.content = text;
    },
  };
  state.held = {
    running: false,
    message: '',
    restart() { this.running = true; },
    stop() { this.running = false; },
    triggered() { this.running = false; state.heldTriggered(); },
  };
  state.Greetd = {
    state: GreetdState.Inactive,
    sessions: [],
    replies: [],
    cancels: 0,
    launches: [],
    createSession(user) { this.sessions.push(user); this.state = GreetdState.Authenticating; },
    respond(response) { this.replies.push(response); },
    cancelSession() { this.cancels++; this.state = GreetdState.Inactive; },
    launch(command) { this.launches.push(command); this.state = GreetdState.Launching; },
    // What greetd passes on from PAM.
    say(message, error = false) { state.onAuthMessage(message, error, false, false); },
    ask(message, echo = false) { state.onAuthMessage(message, false, true, echo); },
    ready() { this.state = GreetdState.ReadyToLaunch; state.onReadyToLaunch(); },
    fail(message = '') { this.state = GreetdState.Inactive; state.onAuthFailure(message); },
  };
  loadFunctions(source, FUNCTIONS, state);
  state.password.text = state.remembered(); // Component.onCompleted.
  state.type = (text) => { state.password.text = text; state.submit(); };
  return state;
}

let s, greetd;

// The named user's PIN, typed first, answers PAM's first secret prompt; what PAM says
// just before it ("use your PIN") is about that answer and never shows.
s = harness('alice@example.com');
greetd = s.Greetd;
s.type('dummy-pin');
assert.deepEqual(greetd.sessions, ['alice@example.com']);
assert.equal(s.phase, 'progress');
greetd.say('Use the Linux Hello PIN for this device.');
assert.equal(s.message, '');
greetd.ask('PIN: ');
assert.deepEqual(greetd.replies, ['dummy-pin']);
assert.equal(s.pending, '');
assert.equal(s.held.running, false);
assert.equal(s.message, '');
greetd.ready();
assert.deepEqual(greetd.launches, [s.session]);

// A typed UPN, then a first Entra sign-in: the password, the number to match, a new
// PIN twice, each asked or shown in turn and answered once in the field.
s = harness();
greetd = s.Greetd;
s.type('');
assert.deepEqual(greetd.sessions, []); // An empty name starts nothing.
s.type('carol@example.com');
assert.deepEqual(greetd.sessions, ['carol@example.com']);
assert.equal(s.pending, '');
greetd.ask('Password: ');
assert.deepEqual(greetd.replies, []);
assert.equal(s.step, 'prompt');
assert.equal(s.prompt, 'Password:');
assert.equal(s.echo, false);
assert.equal(s.phase, 'password');
assert.equal(s.fakeProgress.running, false);
s.type('dummy-password');
assert.equal(s.phase, 'progress');
assert.equal(s.fakeProgress.running, true); // The bar moves after every answer.
s.type('must-not-send'); // The field is closed while PAM works on the answer.
assert.deepEqual(greetd.replies, ['dummy-password']);
greetd.say('Open your Authenticator app, and enter the number 76.');
assert.equal(s.message, 'Open your Authenticator app, and enter the number 76.');
assert.equal(s.held.running, false);
greetd.say('Set up a PIN');
greetd.ask('New PIN: ');
assert.equal(s.prompt, 'New PIN:');
assert.equal(s.message, 'Set up a PIN');
s.type('dummy-new-pin');
assert.equal(s.fakeProgress.running, true);
greetd.ask('Confirm PIN: ');
assert.equal(s.fakeProgress.running, false);
assert.equal(s.prompt, 'Confirm PIN:');
s.type('dummy-new-pin');
assert.deepEqual(greetd.replies, ['dummy-password', 'dummy-new-pin', 'dummy-new-pin']);
greetd.ready();
assert.equal(greetd.launches.length, 1);

// Once a held message shows, the typed password expires, so it can never be sent as
// the new PIN.
s = harness('alice@example.com');
greetd = s.Greetd;
s.type('dummy-password');
greetd.say('Open your Authenticator app, and enter the number 76.');
assert.equal(s.message, '');
s.held.triggered();
assert.equal(s.message, 'Open your Authenticator app, and enter the number 76.');
assert.equal(s.messageIsError, false);
assert.equal(s.pending, '');
greetd.ask('New PIN: ');
assert.deepEqual(greetd.replies, []);
assert.equal(s.step, 'prompt');

// A held message shows before a prompt the password doesn't answer; a visible prompt
// is answered in the clear, an empty answer included.
s = harness('alice@example.com');
greetd = s.Greetd;
s.type('dummy-password');
greetd.say('Number: 76');
greetd.ask('Continue? ', true);
assert.deepEqual(greetd.replies, []);
assert.equal(s.message, 'Number: 76');
assert.equal(s.held.running, false);
assert.equal(s.pending, '');
assert.equal(s.echo, true);
s.type('');
assert.deepEqual(greetd.replies, ['']);

// An error shows at once and expires the typed password just the same: the next secret
// prompt is asked in the field, and a held message is dropped.
s = harness('alice@example.com');
greetd = s.Greetd;
s.type('dummy-pin');
greetd.say('Use the Linux Hello PIN for this device.');
greetd.say('The PIN is no longer valid.', true);
assert.equal(s.held.running, false);
assert.equal(s.pending, '');
assert.equal(s.message, 'The PIN is no longer valid.');
assert.equal(s.messageIsError, true);
greetd.ask('New PIN: ');
assert.deepEqual(greetd.replies, []);
assert.equal(s.step, 'prompt');
assert.equal(s.prompt, 'New PIN:');
assert.equal(s.message, 'The PIN is no longer valid.');

// A visible prompt is asked in the clear, and the typed password answers nothing.
s = harness('alice@example.com');
greetd = s.Greetd;
s.type('dummy-password');
greetd.ask('One-time code: ', true);
assert.deepEqual(greetd.replies, []);
assert.equal(s.echo, true);
assert.equal(s.pending, '');
s.type('424242');
assert.deepEqual(greetd.replies, ['424242']);

// A failure keeps what PAM said was wrong and drops the rest; the field asks again.
s = harness('alice@example.com');
greetd = s.Greetd;
s.type('dummy-pin');
greetd.say('Your account is locked.', true);
greetd.fail();
assert.equal(s.message, 'Your account is locked.');
assert.equal(s.password.failed, true);
assert.equal(s.step, 'password');
assert.equal(s.phase, 'password');
s = harness();
greetd = s.Greetd;
s.type('carol@example.com');
greetd.ask('Password: ');
s.type('wrong');
greetd.say('Approve the sign-in on your phone.');
greetd.fail();
assert.equal(s.message, '');
assert.equal(s.user, ''); // Asking for the name again.
assert.equal(s.step, 'user');
assert.equal(s.prompt, 'Username');
assert.equal(s.echo, true);

// Escape at one of PAM's prompts cancels the sign-in; the next one starts afresh.
s = harness('alice@example.com');
greetd = s.Greetd;
s.type('dummy-password');
greetd.ask('Password: ');
greetd.ask('One-time code: ');
assert.equal(s.step, 'prompt');
s.password.text = 'half-typed';
s.dismiss();
assert.equal(greetd.cancels, 1);
assert.equal(s.password.text, '');
assert.equal(s.step, 'password');
assert.equal(s.pending, '');
s.type('dummy-pin');
greetd.ask('PIN: ');
assert.deepEqual(greetd.sessions, ['alice@example.com', 'alice@example.com']);
assert.deepEqual(greetd.replies, ['dummy-password', 'dummy-pin']);

// Escape while PAM works clears the field only: greetd answers a cancel once PAM returns.
s = harness('alice@example.com');
greetd = s.Greetd;
s.type('dummy-password');
s.dismiss();
assert.equal(greetd.cancels, 0);
assert.equal(s.phase, 'progress');
assert.equal(s.pending, 'dummy-password');

// Once the session launches nothing cancels it.
s = harness('alice@example.com');
greetd = s.Greetd;
s.type('dummy-pin');
greetd.ask('PIN: ');
greetd.ready();
s.cancel();
assert.equal(greetd.cancels, 0);

// A greetd error is a failure.
s = harness('alice@example.com');
s.type('dummy-pin');
s.onError('connection lost');
assert.equal(s.password.failed, true);
assert.equal(s.pending, '');
assert.equal(s.step, 'password');

// The last user: saved when a sign-in succeeds, and in the field when the next login
// screen starts, for Enter to take.
s = harness();
greetd = s.Greetd;
assert.equal(s.password.text, '');
s.type('bob@example.com');
s.type('dummy-pin');
greetd.ask('PIN: ');
greetd.ready();
assert.deepEqual(s.lastUser.saves, ['bob@example.com\n']);
assert.equal(greetd.launches.length, 1);
s = harness('', 'bob@example.com\n');
greetd = s.Greetd;
assert.equal(s.password.text, 'bob@example.com');
assert.equal(s.step, 'user');
s.submit();
assert.deepEqual(greetd.sessions, ['bob@example.com']);
s.type('dummy-pin');
greetd.ask('PIN: ');
greetd.ready();
assert.deepEqual(s.lastUser.saves, []); // Unchanged, so not written again.

// Escape clears it, for another account.
s = harness('', 'bob@example.com\n');
s.dismiss();
assert.equal(s.password.text, '');

// A failed or cancelled sign-in saves nothing, and the field goes back to the saved
// name, never to what was typed (perhaps a password, in the clear).
s = harness('', 'bob@example.com\n');
greetd = s.Greetd;
s.password.text = '';
s.type('dummy-password-typed-as-name');
greetd.fail('Unknown user');
assert.equal(s.password.text, 'bob@example.com');
assert.equal(s.password.failed, true);
s.type('carol@example.com');
greetd.ask('Password: ');
s.dismiss();
assert.equal(s.password.text, 'bob@example.com');
assert.deepEqual(s.lastUser.saves, []);

// Only the first line, without control characters, and nothing over 256 characters.
assert.equal(harness('', 'bob@example.com\x1b[2J\nmallory\n').password.text, 'bob@example.com[2J');
assert.equal(harness('', `${'a'.repeat(257)}\n`).password.text, '');

// A save or read that throws only logs: the session still launches, and a failed
// sign-in still gets back to the name field.
s = harness();
greetd = s.Greetd;
s.lastUser.setText = () => { throw new Error('EACCES'); };
s.type('bob@example.com');
s.type('dummy-pin');
greetd.ask('PIN: ');
greetd.ready();
assert.equal(greetd.launches.length, 1);
s = harness();
greetd = s.Greetd;
s.lastUser.text = () => { throw new Error('EIO'); };
s.type('bob@example.com');
greetd.fail();
assert.equal(s.phase, 'password');
assert.equal(s.step, 'user');
assert.equal(s.password.text, '');

// A named user's login screen neither shows nor saves one.
s = harness('alice@example.com', 'bob@example.com\n');
greetd = s.Greetd;
assert.equal(s.password.text, '');
s.type('dummy-pin');
greetd.ask('PIN: ');
greetd.ready();
assert.deepEqual(s.lastUser.saves, []);

console.log('PASS: login screen conversations: typed UPN, PAM prompts and messages, expiry, cancel and retry, last user');
