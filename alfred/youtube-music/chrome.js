// Drives YouTube Music in Google Chrome, in its web app or a tab, for ytm.py; prints one JSON object.
//
//   osascript -l JavaScript chrome.js exec <javascript>
//   osascript -l JavaScript chrome.js open <url> [new] [focus]
//   osascript -l JavaScript chrome.js focus
//
// Each Chrome process is addressed by pid through ScriptingBridge: with automation
// browsers (headless or remote-debugging instances) running alongside the real one,
// `tell application "Google Chrome"` reaches whichever instance Launch Services picks.

ObjC.import("AppKit");
ObjC.import("ScriptingBridge");

const CHROME = "com.google.Chrome";
const HOST = "music.youtube.com";
// Chrome derives a web app's id from its manifest, so it's the same on every machine.
const WEB_APP = "com.google.Chrome.app.cinhimbnkkaeohfgghhklpknlkffjgod";
const WEB_APP_TIMEOUT_SECONDS = 6;
const REGULAR_APP = 0; // NSApplicationActivationPolicyRegular: headless instances aren't
const AUTO_RETURN_ID = -1;
const ANY_TRANSACTION = 0;
const SEND_AND_WAIT = 0x3 | 0x20; // NSAppleEventSendWaitForReply | NSAppleEventSendCanInteract
const EVENT_TIMEOUT_SECONDS = 10;

// Bridged counts and enums arrive as strings.
function count(collection) {
  return Number(collection.count);
}

function str(value) {
  const unwrapped = ObjC.unwrap(value);
  return typeof unwrapped === "string" ? unwrapped : "";
}

function instances() {
  const running = $.NSRunningApplication.runningApplicationsWithBundleIdentifier(CHROME);
  const found = [];
  for (let i = 0; i < count(running); i++) {
    const app = running.objectAtIndex(i);
    if (Number(app.activationPolicy) !== REGULAR_APP) continue;
    const sb = $.SBApplication.applicationWithProcessIdentifier(app.processIdentifier);
    if (sb && !sb.isNil()) found.push({ app, sb, windows: sb.performSelector("windows") });
  }
  return found;
}

function isYouTubeMusic(url) {
  return new RegExp(`^https://${HOST.replace(/\./g, "\\.")}(/|$)`).test(url);
}

function musicTabs(chromes) {
  const tabs = [];
  for (const chrome of chromes) {
    for (let w = 0; w < count(chrome.windows); w++) {
      const window = chrome.windows.objectAtIndex(w);
      const windowTabs = window.performSelector("tabs");
      const urls = ObjC.deepUnwrap(windowTabs.arrayByApplyingSelector("URL")) || [];
      urls.forEach((url, t) => {
        if (isYouTubeMusic(str(url))) {
          tabs.push({ chrome, window, tab: windowTabs.objectAtIndex(t), index: t + 1 });
        }
      });
    }
  }
  return tabs;
}

// Runs `source` in the tab. Returns undefined when Chrome returns nothing, which is how it
// refuses to run JavaScript from Apple Events.
function runInTab(tab, source) {
  const wrapped = `(() => { try { return JSON.stringify({ ok: true, value: (${source}) }); }
    catch (error) { return JSON.stringify({ ok: false, error: String(error) }); } })()`;
  const raw = str(tab.performSelectorWithObject("executeJavascript:", $(wrapped)));
  return raw ? JSON.parse(raw) : undefined;
}

// Prefers the tab that's playing when several are open.
function bestTab(tabs) {
  if (tabs.length < 2) return tabs[0];
  const playing = tabs.find((candidate) => {
    const result = runInTab(candidate.tab, 'document.querySelector("video")?.paused === false');
    return result && result.value === true;
  });
  return playing || tabs[0];
}

// Whether the tab is the installed web app's window, whose Dock icon is its own app.
function inWebApp(tab) {
  const result = runInTab(tab, 'matchMedia("(display-mode: browser)").matches');
  return Boolean(result && result.value === false && webAppInstalled());
}

function webAppInstalled() {
  return !$.NSWorkspace.sharedWorkspace.URLForApplicationWithBundleIdentifier(WEB_APP).isNil();
}

function shell(command) {
  const app = Application.currentApplication();
  app.includeStandardAdditions = true;
  return app.doShellScript(command);
}

// Opens the web app, or brings its window forward when it's running.
function showWebApp() {
  shell(`/usr/bin/open -b ${WEB_APP}`);
}

function launchWebApp(url) {
  showWebApp();
  if (url === `https://${HOST}/`) return { status: "ok", value: "launched" };
  const deadline = Date.now() + WEB_APP_TIMEOUT_SECONDS * 1000;
  while (Date.now() < deadline) {
    const found = musicTabs(instances())[0];
    if (found) {
      found.tab.setValueForKey($(url), "URL");
      return { status: "ok", value: "launched" };
    }
    delay(0.2);
  }
  return { status: "error", error: "The YouTube Music app didn't open a window" };
}

function focus(found) {
  if (inWebApp(found.tab)) {
    showWebApp();
    return;
  }
  found.window.setValueForKey($.NSNumber.numberWithInteger(found.index), "activeTabIndex");
  found.window.setValueForKey($.NSNumber.numberWithInteger(1), "index");
  // An activate Apple Event: macOS refuses activation requests from background processes.
  found.chrome.sb.activate;
}

function exec(source) {
  const found = bestTab(musicTabs(instances()));
  if (!found) return { status: "no-tab" };
  const result = runInTab(found.tab, source);
  if (!result) {
    // Chrome also returns nothing when the page navigates while the script runs.
    return runInTab(found.tab, "true") ? { status: "ok", value: null } : { status: "js-off" };
  }
  return result.ok ? { status: "ok", value: result.value } : { status: "error", error: result.error };
}

// The frontmost regular instance with a window, else the one with the most windows.
function hostFor(chromes) {
  const withWindows = chromes.filter((chrome) => count(chrome.windows) > 0);
  return (
    withWindows.find((chrome) => chrome.app.active) ||
    withWindows.sort((a, b) => count(b.windows) - count(a.windows))[0] ||
    chromes[0]
  );
}

function fourCharCode(code) {
  return [...code].reduce((value, char) => value * 256 + char.charCodeAt(0), 0);
}

// The "open location" event, sent to one Chrome process: Chrome opens the URL in a new tab
// of its last active window, or in a new window when it has none.
function openLocation(chrome, url) {
  const target = $.NSAppleEventDescriptor.descriptorWithProcessIdentifier(chrome.app.processIdentifier);
  const event = $.NSAppleEventDescriptor.appleEventWithEventClassEventIDTargetDescriptorReturnIDTransactionID(
    fourCharCode("GURL"), fourCharCode("GURL"), target, AUTO_RETURN_ID, ANY_TRANSACTION,
  );
  event.setParamDescriptorForKeyword($.NSAppleEventDescriptor.descriptorWithString(url), fourCharCode("----"));
  const error = $();
  event.sendEventWithOptionsTimeoutError(SEND_AND_WAIT, EVENT_TIMEOUT_SECONDS, error);
  if (!error.isNil()) throw new Error(str(error.localizedDescription));
}

function open(url, flags) {
  const chromes = instances();
  const current = bestTab(musicTabs(chromes));
  if (!current && webAppInstalled()) return launchWebApp(url);
  const existing = flags.includes("new") ? undefined : current;
  let found = existing;
  if (existing) {
    existing.tab.setValueForKey($(url), "URL");
  } else if (chromes.length) {
    openLocation(hostFor(chromes), url);
    found = musicTabs(chromes).find((candidate) => str(candidate.tab.performSelector("URL")) === url);
  } else {
    // No regular Chrome is running; -n keeps the URL away from a headless instance.
    shell(`/usr/bin/open -n -b ${CHROME} ${quoted(url)}`);
    return { status: "ok", value: "launched" };
  }
  if (found && flags.includes("focus")) focus(found);
  return { status: "ok", value: existing ? "reused" : "opened" };
}

function quoted(text) {
  return `'${text.replace(/'/g, `'\\''`)}'`;
}

function dispatch(argv) {
  const [command, argument = "", ...flags] = argv;
  if (command === "exec") return exec(argument);
  if (command === "open") return open(argument, flags);
  if (command === "focus") {
    const found = bestTab(musicTabs(instances()));
    if (!found) return { status: "no-tab" };
    focus(found);
    return { status: "ok", value: true };
  }
  return { status: "error", error: `unknown command: ${command}` };
}

// osascript's entry point.
function run(argv) {
  try {
    return JSON.stringify(dispatch(argv));
  } catch (error) {
    return JSON.stringify({ status: "error", error: String(error) });
  }
}
