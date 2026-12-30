import QtQuick
import QtQuick.Effects
import qs.Commons
import qs.Commons as Commons
import qs.Ui

Item {
  id: root

  property string backgroundPath: ""
  property string videoPosterPath: ""
  property int backgroundVersion: 0
  property string backgroundVersionPrefix: "v"
  property size wallpaperDecodeSize: Qt.size(0, 0)
  property bool fingerprintConfigured: false
  property bool fingerprintUnavailable: false
  property bool authenticatingPassword: false
  // PAM asked something after the password (Service.qml): the field takes
  // the answer, in the clear when PAM says so, with the prompt as placeholder.
  property bool awaitingResponse: false
  property string promptMessage: ""
  property bool responseVisible: false
  // What PAM said without asking, under the field.
  property string conversationMessage: ""
  property bool conversationError: false
  // A setup problem found after locking (Service.qml); shown, never a reason to unlock.
  property string warningMessage: ""
  property string failureMessage: ""
  property int failedAttempts: 0
  property bool inputEnabled: true
  property bool loadBackground: true
  property string passwordText: ""
  property bool syncingPasswordText: false
  property bool viewReady: false

  // The companion's lock service is set up (Service.qml): the field takes the work PIN.
  property bool workPin: false
  readonly property string placeholderText: workPin ? "Enter work PIN" : Commons.I18n.t("lock.enterPassword")
  readonly property int fieldWidth: 381
  readonly property int fieldHeight: 67
  readonly property int outlineThickness: 3
  readonly property int fieldFontSize: Math.round(Style.font.heading * 1.125)
  readonly property int passwordDotFontSize: Math.round(Style.font.heading * 1.33)
  readonly property int passwordDotLetterSpacing: Math.round(Style.font.heading * 0.19)
  // Space to keep clear on each side of the field for the fingerprint icon
  // (icon width plus a gap) so the centered dots never run under it.
  readonly property real fingerprintReserve: fingerprintConfigured ? Math.round(fingerprintIcon.implicitWidth + 12) : 0
  // Shrink the dots to fit once the password outgrows the field, so every
  // keystroke stays visible — otherwise long passwords clip with no feedback.
  readonly property real passwordDotScale: dotMetrics.advanceWidth > 0
    ? Math.min(1, (passwordInput.width - 4) / dotMetrics.advanceWidth)
    : 1
  readonly property bool answering: !authenticatingPassword || awaitingResponse
  readonly property bool masked: !(awaitingResponse && responseVisible)
  // A prompt the field can't fit shows whole under it.
  readonly property bool promptCut: awaitingResponse && (promptMetrics.advanceWidth > passwordInput.width || promptLine !== promptMessage)
  readonly property string promptLine: promptMessage.split("\n").pop()
  readonly property bool showPasswordCursor: inputEnabled && answering && failureMessage.length === 0
  readonly property bool errorState: failureMessage.length > 0
  readonly property var inputBorderSpec: errorState
    ? Border.surfaceSpec("lock", "border-error", Commons.Color.lock.borderError, root.outlineThickness, "border-alpha")
    : Border.surfaceSpec("lock", "border-active", Commons.Color.lock.borderActive, root.outlineThickness, "border-alpha")

  // A video wallpaper shows its still poster: nothing plays behind the lock.
  readonly property bool video: Util.isVideoPath(root.backgroundPath)

  // What the lock shows under PAM's messages, which they leave room for.
  readonly property real belowMessages: (lockAction.visible ? 18 + lockAction.height : 0)
    + (lockWarning.visible ? 48 + lockWarning.height : 0)

  signal submitPassword(string password)
  signal cancelRequested()
  signal recoveryRequested()
  signal passwordTextEdited(string password)
  signal clearFailureRequested()
  signal wakeRequested()

  function forcePasswordFocus() {
    passwordInput.forceActiveFocus()
  }

  function clearPassword() {
    passwordTextEdited("")
  }

  // Waking a DPMS-blanked display can stall the compositor for seconds while
  // the monitor modesets, so the wake key's release arrives late and client-side
  // key repeat floods the field with that character. A held key has no business
  // typing a password; only holding Backspace/Delete to clear stays useful.
  function dropsAutoRepeat(key) {
    return key !== Qt.Key_Backspace && key !== Qt.Key_Delete
  }

  // The prompt and as many of the message's last lines as fit in `rows`, with
  // about `columns` characters to a row, whole words. Short of room, the
  // prompt gives way to the message's last line (a number to match).
  function latestLines(prompt, message, rows, columns) {
    var taken = line => {
      let rows = 1, used = 0
      for (let word of line.split(" ")) {
        if (used > 0 && used + 1 + word.length > columns) { rows++; used = 0 }
        used += (used > 0 ? 1 : 0) + word.length
        // Never a loop: a screen can have no width yet.
        const over = Math.ceil(used / Math.max(1, columns)) - 1
        if (over > 0) { rows += over; used -= over * Math.max(1, columns) }
      }
      return rows
    }
    var asked = prompt === "" ? [] : prompt.split("\n")
    var lines = message === "" ? [] : message.split("\n")
    var needed = () => asked.concat(lines.slice(-1)).reduce((sum, line) => sum + taken(line), 0)
    while (lines.length > 0 && asked.length > 0 && needed() > rows) asked.shift()
    var left = asked.reduce((sum, line) => sum - taken(line), rows)
    var first = lines.length
    while (first > 0 && (left -= taken(lines[first - 1])) >= 0) first--
    return asked.concat(lines.slice(Math.min(first, lines.length - 1))).join("\n")
  }

  // Qt sends a text field its key repeats as fresh presses, each right after a
  // release of its own. Enter is told apart by that, so holding it answers one
  // prompt and not the next one too.
  property double enterReleasedAtMs: 0

  function isEnter(key) {
    return key === Qt.Key_Return || key === Qt.Key_Enter
  }

  function enterHeld(key, atMs) {
    return isEnter(key) && atMs - enterReleasedAtMs < 10
  }

  function syncPasswordText() {
    if (passwordInput.text === passwordText) return
    syncingPasswordText = true
    passwordInput.text = passwordText
    syncingPasswordText = false
  }

  // The field stays enabled but read-only while PAM works on an answer, so
  // Escape still reaches it to cancel.
  function restorePasswordFocus() {
    if (inputEnabled && passwordInput.enabled && !passwordInput.activeFocus) forcePasswordFocus()
  }

  onPasswordTextChanged: syncPasswordText()
  // Shake on a wrong password, not on initial construction or reset to 0.
  onFailedAttemptsChanged: {
    if (!viewReady) return
    if (failedAttempts > 0 && !Style.reduceMotion) {
      shakeAnimation.restart()
    } else {
      shakeAnimation.stop()
      shakeTransform.x = 0
    }
  }
  onInputEnabledChanged: {
    if (inputEnabled) Qt.callLater(forcePasswordFocus)
  }
  onAwaitingResponseChanged: {
    if (awaitingResponse) Qt.callLater(restorePasswordFocus)
  }

  // A VT switch, which the NVIDIA driver forces around every suspend, takes the
  // keyboard away and Qt drops the field's focus with it. Nothing gives it back
  // when the keyboard returns, so typing went nowhere until the field was clicked.
  Window.onActiveFocusItemChanged: Qt.callLater(restorePasswordFocus)
  Component.onCompleted: {
    viewReady = true
    syncPasswordText()
    if (inputEnabled) Qt.callLater(forcePasswordFocus)
  }

  // Measures the masked password at full size; passwordDotScale compares this
  // against the field width to decide how far the dots must shrink to fit.
  TextMetrics {
    id: dotMetrics
    font.family: Style.font.family
    font.pixelSize: root.passwordDotFontSize
    font.letterSpacing: root.passwordDotLetterSpacing
    text: "●".repeat(passwordInput.text.length)
  }

  TextMetrics {
    id: promptMetrics
    font.family: Style.font.family
    font.pixelSize: root.fieldFontSize
    text: root.promptLine
  }

  Rectangle {
    anchors.fill: parent
    color: Commons.Color.background

    BackgroundMedia {
      id: wallpaper
      objectName: "lockWallpaper"
      anchors.fill: parent
      path: root.loadBackground ? (root.video ? root.videoPosterPath : root.backgroundPath) : ""
      version: root.backgroundVersion
      versionPrefix: root.backgroundVersionPrefix
      // Decode only once sized, at the lock's own size: an unsized first
      // request decoded the file at its native resolution, then again once
      // sized. That size is what the lock service keeps decoded ahead of the
      // lock, so the first frame has the wallpaper.
      cached: true
      constrainDecode: true
      decodeSize: root.wallpaperDecodeSize.width > 0 && root.wallpaperDecodeSize.height > 0
        ? root.wallpaperDecodeSize
        : Qt.size(width, height)
    }

    MultiEffect {
      anchors.fill: wallpaper
      source: wallpaper
      autoPaddingEnabled: false
      blurEnabled: root.loadBackground && wallpaper.ready
      blur: 1.0
      blurMax: 128
      blurMultiplier: 1.25
      contrast: -0.08
    }

    MouseArea {
      anchors.fill: parent
      hoverEnabled: true
      onClicked: { root.wakeRequested(); root.forcePasswordFocus() }
      onPositionChanged: root.wakeRequested()
    }

    BorderSurface {
      id: inputField
      width: root.fieldWidth
      height: root.fieldHeight
      anchors.centerIn: parent
      color: Commons.Color.lock.background
      borderSpec: root.inputBorderSpec
      radius: Style.cornerRadius
      clip: true

      transform: Translate {
        id: shakeTransform

        // A head shaking no: four swings that die down, 250ms in all.
        SequentialAnimation on x {
          id: shakeAnimation
          running: false
          NumberAnimation { to: -14; duration: Style.duration(45); easing.type: Easing.OutQuad }
          NumberAnimation { to: 12; duration: Style.duration(65); easing.type: Easing.InOutSine }
          NumberAnimation { to: -8; duration: Style.duration(55); easing.type: Easing.InOutSine }
          NumberAnimation { to: 4; duration: Style.duration(45); easing.type: Easing.InOutSine }
          NumberAnimation { to: 0; duration: Style.duration(40); easing.type: Easing.OutQuad }
        }
      }

      TextInput {
        id: passwordInput
        anchors.fill: parent
        anchors.topMargin: inputField.borderTop
        // Reserve the fingerprint icon's width on both sides so the centered
        // dots stay symmetric and never slide under the icon as they grow.
        anchors.rightMargin: inputField.borderRight + 18 + root.fingerprintReserve
        anchors.bottomMargin: inputField.borderBottom
        anchors.leftMargin: inputField.borderLeft + 18 + root.fingerprintReserve
        verticalAlignment: TextInput.AlignVCenter
        horizontalAlignment: TextInput.AlignHCenter
        activeFocusOnPress: true
        clip: true
        enabled: root.inputEnabled
        readOnly: !root.answering
        echoMode: root.masked ? TextInput.Password : TextInput.Normal
        passwordCharacter: "\u25CF"
        passwordMaskDelay: 0
        color: Commons.Color.lock.text
        selectionColor: Commons.Color.lock.selection
        selectedTextColor: Commons.Color.lock.text
        font.family: Style.font.family
        font.pixelSize: text.length > 0 && root.masked ? Math.max(1, Math.floor(root.passwordDotFontSize * root.passwordDotScale)) : root.fieldFontSize
        font.letterSpacing: text.length > 0 && root.masked ? root.passwordDotLetterSpacing * root.passwordDotScale : 0
        cursorVisible: activeFocus && root.showPasswordCursor && text.length > 0
        cursorDelegate: Rectangle {
          width: 2
          color: Commons.Color.lock.text
          visible: passwordInput.cursorVisible
        }

        onTextChanged: {
          if (!root.syncingPasswordText) root.passwordTextEdited(text)
          if (text.length > 0) {
            root.wakeRequested()
          }
          if (text.length > 0 && root.failureMessage.length > 0) root.clearFailureRequested()
        }

        onAccepted: {
          if (!root.answering) return
          var submitted = root.passwordText
          root.passwordTextEdited("")
          // PAM may ask for Enter alone (touch your key, then press Enter).
          if (submitted.length > 0 || root.awaitingResponse) root.submitPassword(submitted)
        }

        Keys.onReleased: function(event) {
          if (root.isEnter(event.key)) root.enterReleasedAtMs = Date.now()
        }
        Keys.onPressed: function(event) {
          root.wakeRequested()
          if (root.enterHeld(event.key, Date.now()) || (event.isAutoRepeat && root.dropsAutoRepeat(event.key))) {
            event.accepted = true
            return
          }
          // Undo could bring back a secret erased at one prompt in the clear
          // at the next.
          if (event.matches(StandardKey.Undo) || event.matches(StandardKey.Redo)) {
            event.accepted = true
            return
          }
          if (event.modifiers & Qt.ControlModifier && event.key === Qt.Key_R) {
            root.passwordTextEdited("")
            root.recoveryRequested()
            event.accepted = true
          } else if (event.key === Qt.Key_Escape && root.authenticatingPassword && passwordInput.text.length === 0) {
            root.cancelRequested()
            event.accepted = true
          } else if (event.key === Qt.Key_Escape || (event.modifiers & Qt.ControlModifier && event.key === Qt.Key_U)) {
            root.passwordTextEdited("")
            event.accepted = true
          }
        }
      }

      Text {
        textFormat: Text.PlainText
        anchors.fill: passwordInput
        text: root.awaitingResponse ? root.promptLine : (root.authenticatingPassword ? Commons.I18n.t("lock.checking") : (root.failureMessage.length > 0 ? root.failureMessage : root.placeholderText))
        visible: passwordInput.text.length === 0
        color: root.awaitingResponse ? Commons.Color.lock.placeholder : (root.authenticatingPassword ? Commons.Color.lock.text : (root.failureMessage.length > 0 ? Commons.Color.lock.textError : Commons.Color.lock.placeholder))
        font.family: Style.font.family
        font.pixelSize: root.fieldFontSize
        font.italic: !root.authenticatingPassword && root.failureMessage.length > 0
        horizontalAlignment: Text.AlignHCenter
        verticalAlignment: Text.AlignVCenter
        elide: Text.ElideRight
      }

      // Fingerprint hint pinned inside the field's right edge when a sensor is
      // enrolled, so the user knows they can touch to unlock instead of typing.
      // Matches hyprlock, which draws its fingerprint icon in the same spot.
      // A reader the shell cannot reach crosses out rather than disappears, so
      // it stops inviting touches that can never unlock.
      Text {
        id: fingerprintIcon
        objectName: "fingerprintIndicator"
        textFormat: Text.PlainText
        anchors.right: parent.right
        anchors.rightMargin: inputField.borderRight + 18
        anchors.verticalCenter: parent.verticalCenter
        visible: root.fingerprintConfigured
        text: root.fingerprintUnavailable ? "󰺱" : "󰈷"
        color: root.fingerprintUnavailable ? Commons.Color.lock.textError : Commons.Color.lock.placeholder
        font.family: Style.font.family
        font.pixelSize: Math.round(root.fieldFontSize * 1.1)
        horizontalAlignment: Text.AlignHCenter
        verticalAlignment: Text.AlignVCenter
      }
    }

    // The crossed-out icon has no meaning to a user who has never seen it — it
    // is not intuitive that it signals a broken reader — so the words carry the
    // explanation and the icon only reinforces it.
    Text {
      id: fingerprintUnavailableNotice
      objectName: "fingerprintUnavailableNotice"
      textFormat: Text.PlainText
      anchors.top: inputField.bottom
      anchors.topMargin: 18
      anchors.horizontalCenter: inputField.horizontalCenter
      visible: root.fingerprintConfigured && root.fingerprintUnavailable
      text: Commons.I18n.t("lock.fingerprintUnavailable")
      color: Commons.Color.lock.textError
      font.family: Style.font.family
      font.pixelSize: Style.font.heading
      font.italic: true
      horizontalAlignment: Text.AlignHCenter
    }

    // What PAM said without asking: touch your key, the number to match on
    // your phone, why it refused.
    Text {
      id: conversationMessage
      objectName: "conversationMessage"
      textFormat: Text.PlainText
      anchors.top: fingerprintUnavailableNotice.visible ? fingerprintUnavailableNotice.bottom : inputField.bottom
      anchors.topMargin: 18
      anchors.horizontalCenter: inputField.horizontalCenter
      width: Math.min(parent.width - 80, root.fieldWidth * 2)
      visible: text.length > 0
      // The prompt, then as many of the latest lines as fit under it.
      readonly property int room: Math.max(1, Math.floor((parent.height - y - 20 - root.belowMessages) / (font.pixelSize * 1.4)))
      text: root.latestLines(root.promptCut ? root.promptMessage : "", root.conversationMessage, room, width / (font.pixelSize * 0.62))
      color: root.conversationError ? Commons.Color.lock.textError : Commons.Color.lock.text
      font.family: Style.font.family
      font.pixelSize: Style.font.heading
      wrapMode: Text.Wrap
      maximumLineCount: room
      elide: Text.ElideRight
      horizontalAlignment: Text.AlignHCenter
    }

    // The work account's PIN reset, or how to stop what is running.
    Text {
      id: lockAction
      objectName: "lockAction"
      textFormat: Text.PlainText
      anchors.top: conversationMessage.visible ? conversationMessage.bottom
        : (fingerprintUnavailableNotice.visible ? fingerprintUnavailableNotice.bottom : inputField.bottom)
      anchors.topMargin: 18
      anchors.horizontalCenter: inputField.horizontalCenter
      visible: root.inputEnabled
      text: root.authenticatingPassword ? "Cancel (Esc)" : "Reset work PIN (Ctrl+R)"
      color: Commons.Color.lock.placeholder
      font.family: Style.font.family
      font.pixelSize: Style.font.heading
      MouseArea {
        anchors.fill: parent
        onClicked: root.authenticatingPassword ? root.cancelRequested() : root.recoveryRequested()
      }
    }

    Text {
      id: lockWarning
      objectName: "lockWarning"
      anchors.bottom: parent.bottom
      anchors.bottomMargin: 48
      anchors.horizontalCenter: parent.horizontalCenter
      width: Math.min(root.width - 48, 720)
      visible: root.warningMessage.length > 0
      text: root.warningMessage
      textFormat: Text.PlainText
      wrapMode: Text.Wrap
      color: Commons.Color.lock.textError
      font.family: Style.font.family
      font.pixelSize: root.fieldFontSize
      horizontalAlignment: Text.AlignHCenter
    }
  }
}
