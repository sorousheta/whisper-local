"use strict";
const $ = id => document.getElementById(id);
const clock = seconds => [Math.floor(seconds / 60), Math.floor(seconds % 60)]
  .map(x => String(x).padStart(2, "0")).join(":");
const num = new Intl.NumberFormat("fa", {maximumFractionDigits: 2});
const audio = $("audio");
const canvas = $("wave");
const ctx = canvas.getContext("2d");
let model = {}, phase = "idle", clip = null, result = null, recorder;
let poll, liveSince, animation, analyser, meterData, micContext;
const ready = () => model.state === "ready";

function message(text, error = false) {
  $("message").textContent = text;
  $("message").classList.toggle("error", error);
}

function controls() {
  const busy = phase !== "idle";
  const live = phase === "recording";
  $("studio").classList.toggle("live", live);
  $("record").disabled = busy && !live;
  $("recordText").textContent = live ? "توقف ضبط" : "شروع ضبط";
  $("choose").disabled = $("lang").disabled = $("clear").disabled = busy;
  $("review").hidden = !clip || live;
  $("voice").hidden = !clip || clip instanceof File;
  $("run").disabled = !ready() || busy;
  $("run").textContent = phase === "working" ? "در حال تبدیل…" : result ? "تبدیل دوباره" : "تبدیل به متن";
  for (const id of ["txt", "srt", "copy"]) $(id).disabled = !result?.text || busy;
}

async function check(retry = false) {
  clearTimeout(poll);
  $("retry").disabled = true;
  try {
    const response = await fetch(retry ? "/api/retry" : "/api/status",
      { method: retry ? "POST" : "GET" });
    if (!response.ok) throw Error();
    model = await response.json();
    $("spec").textContent = model.model + " · CPU INT8 · " + model.threads + " threads · beam " + model.beam;
    $("stateText").textContent = ready() ? "مدل آماده است" :
      model.state === "error" ? "خطای مدل" : "آماده‌سازی مدل";
    $("detail").textContent = model.state === "error" ?
      "مدل بارگذاری نشد. اینترنت، فضای دیسک و گزارش سرویس رو بررسی کن." :
      "در اجرای اول، مدل از Hugging Face داخل سرویس دانلود می‌شه. می‌تونی در این فاصله صدا رو آماده کنی.";
    $("retry").hidden = model.state !== "error";
  } catch {
    model.state = "offline";
    $("stateText").textContent = "سرویس در دسترس نیست";
    $("detail").textContent = "اتصال به سرویس محلی برقرار نشد. وضعیت اجرای برنامه رو بررسی کن.";
    $("retry").hidden = true;
  }
  $("retry").disabled = false;
  $("notice").hidden = ready();
  $("state").className = "state " + model.state;
  if (!ready() && model.state !== "error") poll = setTimeout(check, 2200);
  controls();
}

function draw() {
  const dpr = devicePixelRatio || 1;
  const w = canvas.clientWidth, h = canvas.clientHeight;
  canvas.width = w * dpr; canvas.height = h * dpr;
  ctx.scale(dpr, dpr);
  ctx.strokeStyle = "#bcf49a"; ctx.lineWidth = 3; ctx.lineCap = "round";
  const live = phase === "recording";
  if (live && analyser) analyser.getByteTimeDomainData(meterData);
  const bars = Math.floor(w / 6);
  for (let i = 0; i < bars; i++) {
    let v = 0.06 + Math.abs(Math.sin(i * 5.31) * Math.cos(i * .15)) * .4;
    if (live && analyser) {
      const start = Math.floor(i * meterData.length / bars);
      const end = Math.floor((i + 1) * meterData.length / bars);
      v = .04;
      for (let k = start; k < end; k++) v = Math.max(v, Math.abs(meterData[k] - 128) / 55);
    }
    const a = Math.min(v, 1) * (h / 2 - 3);
    ctx.beginPath(); ctx.moveTo(3 + 6*i, h/2 - a); ctx.lineTo(3 + 6*i, h/2 + a); ctx.stroke();
  }
  if (live) {
    $("clock").textContent = clock((Date.now() - liveSince) / 1000);
    animation = requestAnimationFrame(draw);
  }
}
new ResizeObserver(() => { if (phase !== "recording") draw(); }).observe(canvas);

function resetOutput() {
  result = null;
  $("text").textContent = "متن اینجا نمایش داده می‌شه.";
  $("text").classList.remove("filled");
  $("parts").hidden = $("metrics").hidden = true;
  $("parts").open = false;
  $("list").replaceChildren();
}
function reset() {
  audio.pause();
  if (audio.src) URL.revokeObjectURL(audio.src);
  audio.removeAttribute("src"); audio.load();
  clip = null;
  $("source").textContent = "میکروفون";
  $("clock").textContent = "00:00";
  resetOutput();
  message("بعد از توقف ضبط، تبدیل به‌صورت خودکار شروع می‌شه.");
  controls();
}
function selectClip(blob, name) {
  if (!blob?.size) return message("صدایی دریافت نشد. دوباره امتحان کن.", true);
  if (blob.size > (model.maxBytes || 52428800)) return message("فایل از ۵۰ مگابایت بزرگ‌تره.", true);
  reset();
  clip = blob;
  $("source").textContent = name;
  audio.src = URL.createObjectURL(clip);
  message("زبان گفتار رو انتخاب کن و «تبدیل به متن» رو بزن.");
  controls();
}
audio.onloadedmetadata = () => {
  if (Number.isFinite(audio.duration)) $("clock").textContent = clock(audio.duration);
};
$("clear").onclick = reset;
$("voice").onclick = () => {
  const link = document.createElement("a");
  link.href = audio.src;
  const ext = clip.type.includes("mp4") ? "m4a" : clip.type.includes("ogg") ? "ogg" : "webm";
  link.download = "voice-" + Date.now() + "." + ext;
  link.click();
};
$("choose").onclick = () => $("file").click();
$("file").onchange = e => {
  const file = e.target.files[0];
  if (file) selectClip(file, file.name);
  e.target.value = "";
};
for (const name of ["dragover", "dragleave", "drop"]) {
  $("studio").addEventListener(name, e => {
    e.preventDefault();
    if (phase !== "idle") return;
    $("studio").classList.toggle("drag", name === "dragover");
    const file = e.dataTransfer.files[0];
    if (name === "drop" && file) selectClip(file, file.name);
  });
}

function releaseMic(stream) {
  cancelAnimationFrame(animation);
  stream?.getTracks().forEach(track => track.stop());
  micContext?.close().catch(() => {});
  micContext = analyser = null;
  phase = "idle"; controls(); draw();
}

$("record").onclick = async () => {
  if (phase === "recording") {
    if (recorder.state === "recording") recorder.stop();
    return;
  }
  if (!navigator.mediaDevices?.getUserMedia || !window.MediaRecorder) {
    return message("با Chrome یا Edge به localhost وصل شو و دسترسی میکروفون رو فعال کن.", true);
  }
  phase = "asking"; controls();
  audio.pause();
  message("اجازه‌ی استفاده از میکروفون رو بده.");
  let stream;
  try {
    stream = await navigator.mediaDevices.getUserMedia({audio: true});
    recorder = new MediaRecorder(stream);
    const chunks = [];
    let failed = false;
    recorder.ondataavailable = e => { if (e.data.size) chunks.push(e.data); };
    recorder.onerror = () => { failed = true; };
    const stopAfter = setTimeout(() => {
      if (recorder.state === "recording") recorder.stop();
    }, ((model.maxSeconds || 600) - 1) * 1000);
    recorder.onstop = () => {
      clearTimeout(stopAfter);
      const data = new Blob(chunks, {type:recorder.mimeType});
      releaseMic(stream);
      if (failed || !data.size) return message("ضبط ناموفق بود. دوباره امتحان کن.", true);
      selectClip(data, "صدای ضبط‌شده");
      if (ready() && clip) transcribe();
    };
    try {
      micContext = new AudioContext();
      analyser = micContext.createAnalyser();
      analyser.fftSize = 1024;
      micContext.createMediaStreamSource(stream).connect(analyser);
      meterData = new Uint8Array(analyser.fftSize);
    } catch { analyser = null; }
    try { recorder.start(500); } catch (e) { clearTimeout(stopAfter); throw e; }
    reset();
    phase = "recording"; controls();
    $("source").textContent = "در حال ضبط";
    message("برای پایان صحبت، «توقف ضبط» رو بزن.");
    liveSince = Date.now(); draw();
  } catch (e) {
    releaseMic(stream);
    message(e.name === "NotAllowedError" ?
      "مجوز میکروفون بسته‌ست. از تنظیمات سایت در نوار آدرس، اجازه‌ی میکروفون رو بده." :
      "ضبط شروع نشد. اتصال میکروفون و تنظیمات دستگاه رو بررسی کن.", true);
  }
};

async function transcribe() {
  if (!clip || phase !== "idle" || !ready()) return;
  phase = "working"; controls(); audio.pause();
  message("در حال پردازش صدا روی CPU…");
  try {
    const response = await fetch("/api/transcribe?language=" + $("lang").value, {
      method:"POST", headers:{"Content-Type":"application/octet-stream"}, body:clip
    });
    const data = await response.json();
    if (!response.ok) {
      if (response.status === 503) check();
      message(data.detail || "تبدیل انجام نشد.", true);
      return;
    }
    resetOutput(); result = data;
    $("clock").textContent = clock(data.duration);
    $("text").textContent = data.text || "گفتاری تشخیص داده نشد.";
    $("text").classList.toggle("filled", !!data.text);
    $("duration").textContent = num.format(data.duration) + " ثانیه";
    $("elapsed").textContent = num.format(data.processing) + " ثانیه";
    $("rtf").textContent = "RTF " + data.rtf.toFixed(3);
    $("language").textContent = ({fa:"فارسی",en:"انگلیسی"})[data.language] || data.language;
    $("metrics").hidden = false;
    $("parts").hidden = !data.segments.length;
    for (const part of data.segments) {
      const jump = document.createElement("button"), time = document.createElement("time");
      time.dir = "ltr"; time.textContent = clock(part.start);
      jump.append(time, document.createTextNode(part.text));
      jump.onclick = () => {
        audio.currentTime = part.start;
        audio.play().catch(() => message("مرورگر نمی‌تونه این فایل رو پخش کنه.", true));
      };
      $("list").append(jump);
    }
    message(data.text ? "تبدیل انجام شد." : "صدا رو بررسی کن و دوباره امتحان کن.");
  } catch {
    message("پاسخی دریافت نشد. اتصال به سرویس محلی رو بررسی کن.", true);
    check();
  } finally { phase = "idle"; controls(); }
}

function timestamp(t) {
  const ms = Math.round(t * 1000);
  return new Date(ms).toISOString().slice(11, 23).replace(".", ",");
}
function save(ext, content) {
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([content], {type:"text/plain;charset=utf-8"}));
  a.download = "whisper-" + result.model + "." + ext;
  a.click(); setTimeout(() => URL.revokeObjectURL(a.href), 2000);
}
$("txt").onclick = () => save("txt", result.text + "\n");
$("srt").onclick = () => save("srt", result.segments.map((s, i) =>
  [i+1, timestamp(s.start) + " --> " + timestamp(s.end), s.text, ""].join("\r\n")).join("\r\n"));
$("copy").onclick = async () => {
  try { await navigator.clipboard.writeText(result.text); message("متن کپی شد."); }
  catch { message("کپی خودکار ممکن نشد. متن رو انتخاب و کپی کن.", true); }
};
$("retry").onclick = () => check(true);
$("run").onclick = transcribe;
controls(); check();
