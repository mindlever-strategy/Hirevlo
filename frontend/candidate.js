const portal = document.querySelector("#portal-content");
const steps = document.querySelector("#portal-steps");
const token = location.pathname.split("/").filter(Boolean).at(-1);
const accessPath = "/api/assessment/" + encodeURIComponent(token);
const switchKey = "tab-switches:" + token;
let session;
let screen = "welcome";
let questionIndex = 0;
let consentChecked = false;
let photoConsent = false;
let devicesChecked = false;
let busy = false;
let recorder;
let stream;
let startedAt = 0;
let timer;
let pendingAnswer;
let clockOffset = 0;
let camera;
let photoDraft;
let codeNote = "";
let ticker;
let stillTimers = [];
const selfView = document.createElement("video");
selfView.muted = true;
selfView.playsInline = true;
selfView.className = "portal-selfview";
const autoStarted = new Set();
const tabSwitches = JSON.parse(sessionStorage.getItem(switchKey) || "{}");

function now() {
  return Date.now() / 1000 + clockOffset;
}

function setSession(data) {
  session = data;
  if (data.server_time) clockOffset = data.server_time - Date.now() / 1000;
}

async function request(path = "", { method = "GET", body, headers = {} } = {}) {
  if (method !== "GET") headers["X-Workflow-Request"] = "1";
  if (body && !(body instanceof Blob)) {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(body);
  }
  const response = await fetch(accessPath + path, { method, body, headers, cache: "no-store" });
  const data = await response.json();
  if (response.status === 401) setTimeout(load, 0);
  if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : "Please try again.");
  return data;
}

const photoMode = () => session.identity_mode === "photo";
const writtenMode = () => session.response_mode === "text";
const timed = () => !!session.reveal_on_start;
const savedAnswer = index => session.answers.find(answer => answer.question_index === index);
const questionAt = index => session.questions[index];
const started = index => questionAt(index).started_epoch != null;
const timeOver = index => timed() && started(index) && now() > questionAt(index).deadline_epoch;
const finished = index => !!savedAnswer(index) || timeOver(index);
// Follow-up questions come after the core ones and may be skipped. Only core questions gate submission.
const followUp = index => questionAt(index)?.kind === "followup";
const coreFinished = () => session.questions.every((_, index) => followUp(index) || finished(index));

function durationLabel(ms) {
  const seconds = Math.max(0, Math.floor(ms / 1000));
  return Math.floor(seconds / 60) + ":" + String(seconds % 60).padStart(2, "0");
}

function player(src) {
  return element("audio", null, { src, controls: "", preload: "metadata", "aria-label": "Play your answer" });
}

function savedAudio(index) {
  return player(accessPath + "/answers/" + index + "/audio");
}

function clearPending() {
  if (pendingAnswer) URL.revokeObjectURL(pendingAnswer.url);
  pendingAnswer = null;
}

function stopTracks() {
  for (const id of stillTimers) clearTimeout(id);
  stillTimers = [];
  if (stream) for (const track of stream.getTracks()) track.stop();
  stream = null;
  selfView.srcObject = null;
}

function stopCamera() {
  if (camera) for (const track of camera.getTracks()) track.stop();
  camera = null;
}

function cardHeading(label, heading, detail) {
  const header = element("div", null, { class: "portal-heading" });
  header.append(element("span", label, { class: "portal-kicker" }), element("h1", heading), element("p", detail));
  return header;
}

function renderProgress() {
  const labels = [["welcome", "Get ready"], ["question", "Answer questions"], ["review", "Review & submit"], ["complete", "Submitted"]];
  if (session.identity_mode && session.identity_mode !== "link") labels.unshift(["verify", "Confirm it's you"]);
  if (photoMode()) labels.splice(labels.findIndex(([id]) => id === "question"), 0, ["photos", "ID & selfie"]);
  const current = labels.findIndex(([id]) => id === screen);
  const row = element("ol", null, { class: "portal-step-list" });
  labels.forEach(([id, label], index) => {
    const item = element("li", null, { class: index < current ? "done" : id === screen ? "current" : "" });
    if (id === screen) item.setAttribute("aria-current", "step");
    item.append(element("span", index < current ? "✓" : String(index + 1), { class: "portal-step-number" }), element("span", label));
    row.append(item);
  });
  steps.replaceChildren(row);
}

async function act(action) {
  if (busy) return;
  busy = true;
  showError(null);
  render();
  try { await action(); }
  catch (error) { showError(error); }
  finally { busy = false; render(); }
}

/* Email code */

function verify() {
  const card = element("section", null, { class: "portal-card" });
  if (session.submitted_at) {
    card.append(cardHeading("Assessment", "Already submitted", "This assessment for the " + session.role_title + " role has been submitted. The recruiting team will contact you about next steps."));
    return card;
  }
  card.append(cardHeading("Confirm it's you", "Enter your email code",
    "We'll send a 6-digit code to " + (session.email_hint || "the email on your application") + ". It keeps your assessment yours, even if this link is forwarded."));
  const send = button(busy ? "Please wait…" : session.code_active || codeNote ? "Send a new code" : "Email me a code",
    () => act(async () => {
      const sent = await request("/code", { method: "POST" });
      codeNote = "Code sent to " + sent.email_hint + ". It expires in 10 minutes. Check your spam folder if you don't see it.";
      session.code_active = true;
    }), !(session.code_active || codeNote), busy);
  const entry = element("div", null, { class: "portal-code" });
  const input = element("input", null, { type: "text", inputmode: "numeric", autocomplete: "one-time-code", maxlength: "6", pattern: "[0-9]{6}", "aria-label": "6-digit code", placeholder: "123456" });
  const confirm = button(busy ? "Checking…" : "Confirm", () => act(async () => {
    setSession(await request("/verify", { method: "POST", body: { code: input.value.trim() } }));
    codeNote = "";
    route();
  }), true, busy);
  input.addEventListener("keydown", event => { if (event.key === "Enter") confirm.click(); });
  entry.append(input, confirm);
  card.append(send);
  if (codeNote) card.append(element("p", codeNote, { class: "portal-note" }));
  if (session.code_active || codeNote) card.append(entry);
  return card;
}

/* Welcome, device check and consent */

async function checkDevices() {
  await act(async () => {
    if (!navigator.mediaDevices?.getUserMedia || !window.MediaRecorder) throw new Error("Audio recording needs a supported browser and secure connection.");
    try {
      const test = await navigator.mediaDevices.getUserMedia({ audio: true, video: photoMode() });
      for (const track of test.getTracks()) track.stop();
      devicesChecked = true;
    } catch (error) {
      devicesChecked = false;
      if (error.name === "NotAllowedError" || error.name === "NotFoundError") throw new Error(photoMode() ?
        "We couldn't use your microphone or camera. Allow access and check again. If you can't use a camera, contact the recruiting team: they can switch you to an emailed code instead." :
        "Microphone access was denied. Allow access and try the check again.");
      throw error;
    }
  });
}

// Requirement 11.1: every consent step says follow-up questions may be included, whether or not this session has any.
const followUpNote = () =>
  [element("p", "After the main questions, you may also be asked a few follow-up questions about your application. They are optional and you can skip them.", { class: "portal-note" })];

function welcome() {
  const card = element("section", null, { class: "portal-card" });
  if (writtenMode()) {
    card.append(cardHeading("Written assessment", "Welcome, " + session.candidate_name, "Answer the same assessment questions in writing. The recruiting team will review your answers using the published rubric."));
    card.append(...followUpNote(), button("Begin written assessment", () => act(async () => {
      setSession(await request("/consent", { method: "POST", body: { accepted: true } })); route();
    }), true, busy));
    return card;
  }
  card.append(cardHeading("You're shortlisted", "Welcome, " + session.candidate_name, "Complete a short voice assessment for the " + session.role_title + " role."));
  const facts = element("div", null, { class: "portal-facts" });
  const perAnswer = session.max_recording_seconds % 60 ? session.max_recording_seconds + " sec" : session.max_recording_seconds / 60 + " min";
  const summary = [["Questions", session.questions.length], ["Per answer", perAnswer]];
  if (timed()) summary.push(["To prepare", session.prep_seconds + " sec"]);
  if (session.max_attempts != null) summary.push(["Recordings", session.max_attempts + " per question"]);
  for (const [label, value] of summary) {
    const item = element("div", null, { class: "portal-fact" });
    item.append(element("strong", String(value)), element("small", label));
    facts.append(item);
  }
  card.append(facts);
  if (timed()) card.append(element("p", "Each question appears only when you press Show question. You then have " + session.prep_seconds +
    " seconds to think before recording starts by itself, and a time limit to save your answer. Stay on this page while you answer.", { class: "portal-note" }));
  const checklist = element("div", null, { class: "portal-checklist" });
  const devices = element("div", null, { class: "portal-check" });
  const copy = element("div");
  const what = photoMode() ? "microphone and camera" : "microphone";
  copy.append(element("strong", photoMode() ? "Microphone and camera check" : "Microphone check"),
    element("p", devicesChecked ? "Your " + what + " " + (photoMode() ? "are" : "is") + " ready." : "Allow " + what + " access so you can record your answers."));
  devices.append(element("span", devicesChecked ? "✓" : "◉", { class: "portal-check-icon" }), copy,
    button(busy ? "Checking…" : devicesChecked ? "Check again" : "Check " + what, checkDevices, false, busy));
  checklist.append(devices);
  const start = button(busy ? "Please wait…" : "Begin assessment →", () => act(async () => {
    if (!session.consent_at) setSession(await request("/consent", { method: "POST", body: { accepted: true, photos: photoConsent } }));
    route();
  }), true, true);
  const ready = () => { start.disabled = busy || !devicesChecked || (!session.consent_at && (!consentChecked || (photoMode() && !photoConsent))); };
  const consent = (text, checked, change) => {
    const label = element("label", null, { class: "portal-consent" });
    const input = element("input", null, { type: "checkbox" });
    input.checked = checked;
    input.disabled = busy;
    input.addEventListener("change", () => { change(input.checked); ready(); });
    label.append(input, element("span", text));
    return label;
  };
  checklist.append(consent("I consent to recording and storing my answers, AI transcription and rubric-based evaluation for this hiring assessment. The recruiting team may review the recordings and supporting evidence.",
    consentChecked, value => { consentChecked = value; }));
  if (photoMode()) checklist.append(consent("I agree to an ID photo, a selfie and a few webcam stills taken while I answer. They're used only to confirm it's me answering, compared by a person (no automatic face matching), and deleted 30 days after hiring for this role ends, or sooner if I ask for my data to be erased.",
    photoConsent, value => { photoConsent = value; }));
  const actions = element("div", null, { class: "portal-actions" });
  actions.append(element("small", "Saved answers can be resumed using your assessment link."), start);
  checklist.append(...followUpNote());
  card.append(checklist, actions);
  ready();
  return card;
}

/* ID photo and selfie */

function grabFrame(video) {
  const width = Math.min(640, video.videoWidth || 640);
  const height = Math.round(width * (video.videoHeight || 480) / (video.videoWidth || 640));
  const canvas = element("canvas", null, { width, height });
  canvas.getContext("2d").drawImage(video, 0, 0, width, height);
  return new Promise(resolve => canvas.toBlob(resolve, "image/jpeg", 0.8));
}

async function startCamera(video) {
  try {
    camera ||= await navigator.mediaDevices.getUserMedia({ video: { width: 640 } });
    video.srcObject = camera;
    await video.play();
  } catch {
    showError(new Error("We couldn't use your camera. Allow camera access and reload. If you can't use a camera, contact the recruiting team: they can switch you to an emailed code instead."));
  }
}

function photos() {
  const card = element("section", null, { class: "portal-card" });
  const kind = session.photos.id_document ? "selfie" : "id_document";
  const done = session.photos.id_document && session.photos.selfie;
  if (done) {
    stopCamera();
    card.append(cardHeading("Identity photos", "Thanks, both photos are saved", "You can retake them until you start the first question."),
      button("Retake ID photo", () => { session.photos.id_document = false; render(); }), button("Retake selfie", () => { session.photos.id_document = true; session.photos.selfie = false; render(); }));
    const actions = element("div", null, { class: "portal-actions" });
    actions.append(element("small", "Your camera stays on while you record answers. A few stills are taken at random moments."),
      button("Continue to the questions →", () => { screen = "question"; questionIndex = nextOpen(); render(); }, true));
    card.append(actions);
    return card;
  }
  card.append(cardHeading("Identity photos · " + (kind === "id_document" ? "1 of 2" : "2 of 2"), kind === "id_document" ? "Photograph your ID" : "Take a selfie",
    kind === "id_document" ? "Hold your college ID or another photo ID up to the camera so your photo and name can be read." : "Look at the camera with your face clearly visible and good light."));
  const frame = element("div", null, { class: "portal-camera" });
  const actions = element("div", null, { class: "portal-actions" });
  if (photoDraft?.kind === kind) {
    frame.append(element("img", null, { src: photoDraft.url, alt: "Your photo" }));
    actions.append(button("Retake", () => { URL.revokeObjectURL(photoDraft.url); photoDraft = null; render(); }, false, busy),
      button(busy ? "Saving…" : "Use this photo", () => act(async () => {
        await request("/captures/" + kind, { method: "PUT", body: photoDraft.blob, headers: { "Content-Type": "image/jpeg" } });
        URL.revokeObjectURL(photoDraft.url);
        photoDraft = null;
        setSession(await request());
      }), true, busy));
  } else {
    const video = element("video", null, { autoplay: "", playsinline: "", muted: "" });
    video.muted = true;
    frame.append(video);
    startCamera(video);
    actions.append(element("small", "Photos are taken in your browser; nothing is uploaded until you choose Use this photo."),
      button("Take photo", async () => {
        const blob = await grabFrame(video);
        if (blob) { photoDraft = { kind, blob, url: URL.createObjectURL(blob) }; render(); }
      }, true, busy));
  }
  card.append(frame, actions);
  return card;
}

/* Questions */

function nextOpen() {
  const index = session.questions.findIndex((_, position) => !finished(position));
  return index < 0 ? 0 : index;
}

function chooseMimeType() {
  return ["audio/webm;codecs=opus", "audio/ogg;codecs=opus", "audio/mp4", "audio/webm"].find(type => MediaRecorder.isTypeSupported(type));
}

function scheduleStills(index, attempt) {
  // Two stills at random moments in the first part of the answer, sent while recording.
  for (const delay of [2000 + Math.random() * 6000, 9000 + Math.random() * 20000]) {
    stillTimers.push(setTimeout(async () => {
      if (recorder?.state !== "recording" || !selfView.videoWidth) return;
      try {
        const blob = await grabFrame(selfView);
        if (blob) attempt.stills.push({ blob, stored: false });
      } catch (_) { attempt.stillFailed = true; }
    }, delay));
  }
}

async function startRecording() {
  if (busy || recorder?.state === "recording" || timeOver(questionIndex)) return;
  busy = true;
  showError(null);
  render();
  try {
    if (!navigator.mediaDevices?.getUserMedia || !window.MediaRecorder) throw new Error("Use a browser that supports microphone recording on a secure connection.");
    stopCamera();
    stream = await navigator.mediaDevices.getUserMedia({ audio: true, video: photoMode() ? { width: 640 } : false });
    const audio = new MediaStream(stream.getAudioTracks());
    const type = chooseMimeType();
    recorder = type ? new MediaRecorder(audio, { mimeType: type }) : new MediaRecorder(audio);
    const chunks = [];
    const attempt = { id: crypto.randomUUID(), stills: [], stillFailed: false };
    let failed = false;
    const index = questionIndex;
    recorder.addEventListener("dataavailable", event => { if (event.data.size) chunks.push(event.data); });
    recorder.addEventListener("error", () => {
      failed = true;
      showError(new Error("Recording was interrupted. Try recording again."));
      if (recorder.state !== "inactive") recorder.stop();
    });
    recorder.addEventListener("stop", () => {
      clearInterval(timer);
      const duration = Math.max(1, Math.min(session.max_recording_seconds * 1000, Math.round(performance.now() - startedAt)));
      const blob = new Blob(chunks, { type: recorder.mimeType || type || "audio/webm" });
      stopTracks();
      recorder = null;
      if (!failed && blob.size) {
        clearPending();
        pendingAnswer = { index, blob, duration, url: URL.createObjectURL(blob), attempt };
      } else if (!failed) showError(new Error("No audio was captured. Please record your answer again."));
      render();
    });
    if (photoMode()) {
      selfView.srcObject = stream;
      selfView.play().catch(() => {});
      scheduleStills(index, attempt);
    }
    recorder.start();
    startedAt = performance.now();
    timer = setInterval(() => {
      const elapsed = performance.now() - startedAt;
      const display = document.querySelector("#record-timer");
      if (display) display.textContent = durationLabel(Math.min(elapsed, session.max_recording_seconds * 1000));
      const late = timed() && now() > questionAt(index).deadline_epoch - 5;
      if ((elapsed >= session.max_recording_seconds * 1000 || late) && recorder?.state === "recording") recorder.stop();
    }, 200);
  } catch (error) {
    stopTracks();
    recorder = null;
    showError(new Error(error.name === "NotAllowedError" ? "Allow microphone" + (photoMode() ? " and camera" : "") + " permission and try recording again." : error.message || "Recording could not start."));
  } finally { busy = false; render(); }
}

function advance() {
  const later = session.questions.findIndex((_, index) => index > questionIndex && !finished(index));
  if (later >= 0) questionIndex = later;
  else if (session.questions.every((_, index) => finished(index))) screen = "review";
  else questionIndex = nextOpen();
  render();
}

async function saveAndContinue() {
  if (!pendingAnswer || busy) return;
  const answer = pendingAnswer;
  await act(async () => {
    // The same attempt ID is used for every retry and its associated webcam images.
    for (const still of answer.attempt.stills.filter(item => !item.stored)) {
      try {
        const result = await request("/captures/answer_still?question=" + answer.index, { method: "PUT", body: still.blob,
          headers: { "Content-Type": "image/jpeg", "X-Attempt-Id": answer.attempt.id } });
        still.stored = result.stored;
      } catch (_) { answer.attempt.stillFailed = true; }
    }
    if (photoMode() && (answer.attempt.stillFailed || !answer.attempt.stills.length || answer.attempt.stills.some(item => !item.stored))) {
      if (!confirm("Some camera stills could not be stored. Recruiting will see missing evidence. Continue saving your answer?")) return;
    }
    try { setSession(await request("/answers/" + answer.index, { method: "PUT", body: answer.blob, headers: {
      "Content-Type": answer.blob.type, "X-Audio-Duration-Ms": String(answer.duration), "X-Tab-Switches": String(tabSwitches[answer.index] || 0),
      "X-Attempt-Id": answer.attempt.id,
    } })); }
    catch (error) {
      // A successful write can outlive an interrupted response. Check the server before retrying.
      const current = await request();
      if (!current.answers?.some(item => item.question_index === answer.index && item.attempt_id === answer.attempt.id)) throw error;
      setSession(current);
    }
    clearPending();
    busy = false;
    advance();
  });
}

function revealQuestion() {
  act(async () => { setSession(await request("/questions/" + questionIndex + "/start", { method: "POST" })); });
}

function tick() {
  if (screen !== "question" || !session?.questions || !timed() || !started(questionIndex)) return;
  const question = questionAt(questionIndex);
  const prepLeft = question.started_epoch + session.prep_seconds - now();
  const prep = document.querySelector("#prep-timer");
  if (prep) prep.textContent = durationLabel(prepLeft * 1000);
  const left = document.querySelector("#deadline-timer");
  if (left) left.textContent = durationLabel((question.deadline_epoch - now()) * 1000);
  if (prepLeft <= 0 && prep) render();
  if (prepLeft <= 0 && !savedAnswer(questionIndex) && !pendingAnswer && !recorder && !busy && !autoStarted.has(questionIndex) && !timeOver(questionIndex)) {
    autoStarted.add(questionIndex);
    startRecording();
  }
  if (timeOver(questionIndex) && !recorder && document.querySelector("#deadline-timer")) render();
}

function question() {
  const card = element("section", null, { class: "portal-card portal-question" });
  if (writtenMode()) {
    const area = element("textarea", null, { rows: "8", maxlength: "8000", "aria-label": "Your written response" });
    area.value = savedAnswer(questionIndex)?.response || "";
    card.append(cardHeading((followUp(questionIndex) ? "Follow-up question " : "Question ") + (questionIndex + 1) + " of " + session.questions.length, questionAt(questionIndex).text, followUp(questionIndex) ? "A follow-up about your application. You can skip it." : "Your response will be reviewed by a person."), area,
      button("Previous", () => { questionIndex--; render(); }, false, questionIndex === 0 || busy),
      ...(followUp(questionIndex) ? [button("Skip follow-up questions", () => { screen = "review"; render(); }, false, busy)] : []),
      button("Save and continue", () => act(async () => {
        setSession(await request("/answers/" + questionIndex + "/text", { method: "PUT", body: { response: area.value } })); advance();
      }), true, busy));
    return card;
  }
  const recording = recorder?.state === "recording";
  const saved = savedAnswer(questionIndex);
  const pending = pendingAnswer?.index === questionIndex ? pendingAnswer : null;
  const progress = element("div", null, { class: "portal-progress" });
  progress.append(element("span", "Question " + (questionIndex + 1) + " of " + session.questions.length),
    element("span", session.answers.length + " saved"), element("progress", null, { value: questionIndex + 1, max: session.questions.length, "aria-label": "Question progress" }));
  const actions = element("div", null, { class: "portal-actions" });
  const previous = button("← Previous", () => { questionIndex--; render(); }, false, questionIndex === 0 || !!pending || recording || busy);
  if (timed() && !started(questionIndex)) {
    const prompt = element("div", null, { class: "portal-prompt" });
    prompt.append(element("span", "READY WHEN YOU ARE", { class: "portal-kicker" }), element("h1", "Question " + (questionIndex + 1)),
      element("p", "When you press Show question, it appears and you get " + session.prep_seconds + " seconds to think. Recording then starts by itself. Stay on this page until your answer is saved."));
    const skip = session.questions.some((_, index) => index !== questionIndex && !finished(index));
    actions.append(previous, ...(skip ? [button("Skip for now", advance, false, busy)] : []),
      ...(followUp(questionIndex) ? [button("Skip follow-up questions", () => { screen = "review"; render(); }, false, busy)] : []), button(busy ? "Please wait…" : "Show question →", revealQuestion, true, busy));
    card.append(progress, prompt, actions);
    return card;
  }
  const question = questionAt(questionIndex);
  const prompt = element("div", null, { class: "portal-prompt" });
  prompt.append(element("span", followUp(questionIndex) ? "FOLLOW-UP ABOUT YOUR APPLICATION (OPTIONAL)" : "YOUR QUESTION", { class: "portal-kicker" }), element("h1", question.text));
  const over = timeOver(questionIndex);
  const preparing = timed() && !saved && !pending && !recording && now() < question.started_epoch + session.prep_seconds;
  if (timed() && !over) {
    const clocks = element("p", null, { class: "portal-clocks" });
    if (preparing) clocks.append("Recording starts in ", element("strong", durationLabel((question.started_epoch + session.prep_seconds - now()) * 1000), { id: "prep-timer" }), " · ");
    clocks.append("Time left to save: ", element("strong", durationLabel((question.deadline_epoch - now()) * 1000), { id: "deadline-timer" }));
    prompt.append(clocks);
  } else if (!timed()) prompt.append(element("p", "Take a moment to think. Answer naturally and use examples where relevant."));
  const recordingPanel = element("div", null, { class: "portal-recording" + (recording ? " recording-active" : "") });
  const limit = question.max_attempts;
  const used = saved?.attempts || 0;
  const canSaveAnother = !over && (limit == null || used < limit);
  if (over && !saved) {
    recordingPanel.append(element("span", "⏱", { class: "portal-record-icon", "aria-hidden": "true" }),
      element("p", "Time's up for this question. It's marked as unanswered, and you can carry on with the rest."));
  } else {
    const recordMark = element("span", recording ? "■" : "◉", { class: "portal-record-icon", "aria-hidden": "true" });
    const timerLabel = element("strong", recording ? durationLabel(performance.now() - startedAt) : durationLabel(pending?.duration || saved?.duration_ms || 0), { id: "record-timer" });
    const savedNote = canSaveAnother ? "Your answer is saved. You can record again if you want." : over ? "Your answer is saved. The time for this question is over." : "Your answer is saved. You have used all your recordings for this question.";
    recordingPanel.append(recordMark, timerLabel,
      element("p", recording ? "Recording your answer…" : pending ? "Listen to your recording before saving." : saved ? savedNote : preparing ? "Think about your answer. Recording starts by itself." : "Press record when you're ready to speak."));
    if (recording && photoMode()) recordingPanel.append(selfView);
    if (limit != null && !recording) recordingPanel.append(element("small", "Recordings saved for this question: " + used + " of " + limit, { class: "portal-attempts" }));
    if (recording) recordingPanel.append(button("Stop recording", () => recorder?.stop(), true));
    else if (pending || canSaveAnother) recordingPanel.append(button(pending || saved ? "Record again" : preparing ? "Start now" : busy ? "Please wait…" : "Start recording", startRecording, !pending && !saved, busy || (over && !pending)));
    if (!recording && pending) recordingPanel.append(player(pending.url), element("span", "Recording ready to save", { class: "badge badge-attention" }));
    else if (!recording && saved) recordingPanel.append(savedAudio(questionIndex), element("span", "Saved", { class: "badge badge-success" }));
  }
  const last = session.questions.every((_, index) => index === questionIndex || finished(index));
  if (followUp(questionIndex) && !recording && !pending) actions.append(button("Skip follow-up questions", () => { screen = "review"; render(); }, false, busy));
  const next = button(busy ? "Saving…" : pending ? "Save answer & continue →" : last ? "Review answers →" : "Next question →",
    pending ? saveAndContinue : advance, true, !!recording || busy || (!pending && !saved && !over && !(timed() && !last)));
  actions.append(previous, next);
  card.append(progress, prompt, recordingPanel, actions);
  return card;
}

/* Review and submit */

function reviewAnswers() {
  const card = element("section", null, { class: "portal-card" });
  card.append(cardHeading("Almost finished", "Review your answers", writtenMode() ? "Review your written responses before submitting." : "Listen to each recording and make any changes before submitting your assessment."));
  const list = element("div", null, { class: "portal-review-list" });
  session.questions.forEach((prompt, index) => {
    if (followUp(index) && !followUp(index - 1)) list.append(element("h2", "Follow-up questions about your application. You may skip these.", { class: "portal-review-subheading" }));
    const row = element("div", null, { class: "portal-review-answer" });
    const saved = savedAnswer(index);
    const heading = element("div", null, { class: "portal-review-heading" });
    const status = saved ? writtenMode() ? "Saved" : "Saved · " + durationLabel(saved.duration_ms) : timeOver(index) ? "Time ran out" : "Missing answer";
    const skipped = followUp(index) && !saved && !timeOver(index);
    heading.append(element("strong", (followUp(index) ? "Follow-up question " : "Question ") + (index + 1)),
      element("span", skipped ? "Skipped" : status, { class: "badge " + (saved || skipped ? "badge-success" : "badge-attention") }));
    row.append(heading, element("p", prompt.text || "Not opened yet"));
    if (saved) row.append(writtenMode() ? element("p", saved.response) : savedAudio(index));
    if (!timeOver(index)) row.append(button(saved ? "Edit answer" : "Answer now", () => { questionIndex = index; screen = "question"; render(); }, false, busy));
    list.append(row);
  });
  const actions = element("div", null, { class: "portal-actions" });
  actions.append(element("small", "After submission, your recordings are locked for review."),
    button(busy ? "Submitting…" : "Submit assessment →", () => act(async () => {
      setSession(await request("/submit", { method: "POST" }));
      stopCamera();
      screen = "complete";
    }), true, busy || !coreFinished()));
  card.append(list, actions);
  return card;
}

function completed() {
  const card = element("section", null, { class: "portal-card portal-completed" });
  card.append(element("div", "✓", { class: "portal-success-mark" }), element("h1", "Assessment submitted"),
    element("p", "Thank you, " + session.candidate_name + ". Your " + session.answers.length + " responses have been received for the " + session.role_title + " role."),
    element("div", "Submitted · " + new Date(session.submitted_at).toLocaleString(), { class: "portal-receipt" }),
    element("p", "The recruiting team will review your responses and contact you about the next steps.", { class: "muted" }));
  return card;
}

function render() {
  if (!session) return;
  renderProgress();
  const views = { verify, welcome, photos, question, review: reviewAnswers, complete: completed };
  const card = views[screen]();
  appendCandidateStatus(card, session);
  portal.replaceChildren(card);
}

function route() {
  if (session.verification_required) screen = "verify";
  else if (session.submitted_at) screen = "complete";
  else if (!session.consent_at) screen = "welcome";
  else if (!writtenMode() && !devicesChecked && !session.questions.every((_, index) => finished(index))) screen = "welcome";
  else if (photoMode() && !(session.photos.id_document && session.photos.selfie) && !session.questions.some((_, index) => started(index))) screen = "photos";
  else if (session.questions.every((_, index) => finished(index))) screen = "review";
  else { screen = "question"; questionIndex = nextOpen(); }
}

document.addEventListener("visibilitychange", () => {
  // Leaving the page during a timed question is counted and shown to reviewers. It isn't scored.
  if (document.hidden && screen === "question" && session && timed() && started(questionIndex) && !timeOver(questionIndex)) {
    tabSwitches[questionIndex] = (tabSwitches[questionIndex] || 0) + 1;
    sessionStorage.setItem(switchKey, JSON.stringify(tabSwitches));
  }
});

window.addEventListener("beforeunload", event => {
  if (pendingAnswer || recorder?.state === "recording") { event.preventDefault(); event.returnValue = ""; }
});

async function load() {
  try {
    setSession(await request());
    route();
    render();
    ticker ||= setInterval(tick, 250);
  } catch (error) {
    showError(error);
    portal.replaceChildren(cardHeading("Assessment access", "Unable to open your assessment", "Please contact the recruiting team for help with your access link."));
  }
}

load();
