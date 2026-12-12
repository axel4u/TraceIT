// The React shell owns the controls. This module handles the streamed DOM and browser APIs.
import { buildWaterfall, initMotion, reveal } from './scene.js';

export function connectInvestigation() {
  const $ = id => document.getElementById(id);
  const make = (tag, text, cls) => {
    const element = document.createElement(tag);
    if (text !== undefined) element.textContent = text;
    if (cls) element.className = cls;
    return element;
  };
  const sessionInput = $('session'), clientInput = $('client');
  sessionInput.value = localStorage.getItem('investigation-session') || crypto.randomUUID().slice(0, 12);
  clientInput.value = localStorage.getItem('investigation-client') || 'acme';
  let revision = 0;
  const tabNames = ['review', 'timeline', 'evidence'];
  const modelNames = new Map();
  let liveModels = false;
  const systemDark = matchMedia('(prefers-color-scheme: dark)');
  const themeSelect = $('theme');
  const savedTheme = localStorage.getItem('traceit-theme');
  themeSelect.value = ['light','dark','system'].includes(savedTheme) ? savedTheme : 'system';

  // First-run guide. It opens on this browser's first visit only: "seen" is saved as soon as it shows,
  // so a reload or a later visit never brings it back unless the user picks Settings → Show guide.
  const GUIDE_KEY = 'traceit-guide:v1';
  const guideEl = $('guide');
  let guide;
  try { guide = JSON.parse(localStorage.getItem(GUIDE_KEY)) || {}; } catch { guide = {}; }
  guide = {seen: guide.seen === true, done: Array.isArray(guide.done) ? guide.done : []};
  const saveGuide = () => localStorage.setItem(GUIDE_KEY, JSON.stringify(guide));
  function renderGuide() {
    const steps = [...guideEl.querySelectorAll('[data-step]')];
    steps.forEach(li => { li.dataset.done = String(guide.done.includes(li.dataset.step)); });
    const next = steps.find(li => li.dataset.done !== 'true');
    $('guide-progress').textContent = steps.filter(li => li.dataset.done === 'true').length + ' of ' + steps.length;
    $('guide-next').textContent = next ? 'Next: ' + next.querySelector('.guide-text').textContent
      : 'All done. Hide the guide whenever you like.';
  }
  function showGuide() {
    guideEl.classList.remove('hidden');
    guideEl.open = true;
    renderGuide();
  }
  function markGuide(step) {
    if (guide.done.includes(step)) return;
    guide.done.push(step);
    saveGuide();
    renderGuide();
    if (step === 'investigate') guideEl.open = false;  // fold to its one-line summary once work starts
  }
  if (!guide.seen) {
    guide.seen = true;
    saveGuide();
    showGuide();
  }
  guideEl.addEventListener('click', event => {
    const button = event.target.closest('[data-action]');
    if (!button) return;
    const action = button.dataset.action;
    if (action === 'investigate') $('sample').click();
    if (action === 'followup') {
      $('prompt').value = 'Was it the bidding change on Tuesday?';
      $('prompt').focus();
    }
    if (action === 'refusal') {
      $('settings').open = true;
      $('client').focus();
    }
  });
  $('guide-hide').addEventListener('click', () => guideEl.classList.add('hidden'));
  $('show-guide').addEventListener('click', () => {
    $('settings').open = false;
    showGuide();
    guideEl.scrollIntoView({block: 'nearest'});
  });

  function applyTheme() {
    document.documentElement.dataset.theme =
      themeSelect.value === 'system' ? (systemDark.matches ? 'dark' : 'light') : themeSelect.value;
    document.documentElement.classList.toggle('dark', document.documentElement.dataset.theme === 'dark');
  }
  themeSelect.addEventListener('change', () => {
    localStorage.setItem('traceit-theme',themeSelect.value);
    applyTheme();
  });
  systemDark.addEventListener('change',applyTheme);
  applyTheme();

  function toggleInspector(open, restoreFocus = false) {
    $('sidebar').classList.toggle('hidden',!open);
    $('shell').classList.toggle('has-inspector',open);
    $('toggle-inspector').setAttribute('aria-expanded',String(open));
    refreshMotion?.();
    if (open && matchMedia('(max-width: 730px)').matches) jump($('sidebar'));
    if (!open && restoreFocus) $('toggle-inspector').focus();
  }

  function configureDictation() {
    const button = $('voice');
    const note = $('voice-status');
    const prompt = $('prompt');
    const Audio = window.AudioContext || window.webkitAudioContext;
    const windowsHelp = /Windows/.test(navigator.userAgent) ? ' You can also focus the message box and press Win + H.' : '';
    let localVoice = false;
    fetch('/voice').then(response => response.json())
      .then(config => { localVoice = config.local === true; }).catch(() => {});
    let recognition;
    let finishLocal;
    let failed = false;
    function say(text, error = false) {
      note.textContent = text;
      note.classList.toggle('has-error',error);
    }
    function addTranscript(text) {
      if (text) prompt.value = [prompt.value.trimEnd(),text].filter(Boolean).join(' ');
    }
    function setListening(listening) {
      const label = listening ? 'Stop dictation' : 'Start dictation';
      button.setAttribute('aria-pressed',String(listening));
      button.setAttribute('aria-label',label);
      button.title = label;
      $('send').disabled = listening;
    }
    async function recordLocally() {
      const startRevision = revision;
      const sampleRate = 16000;
      const maxSamples = 20 * sampleRate;
      const chunks = [];
      let size = 0;
      let microphone, context, timer, url;
      button.disabled = true;
      say('Opening the microphone…');
      try {
        context = new Audio({sampleRate});
        const resumed = context.resume();
        microphone = await navigator.mediaDevices.getUserMedia({audio:{channelCount:1}});
        await resumed;
        if (context.sampleRate !== sampleRate || !context.audioWorklet) throw Error('Unsupported audio capture');
        url = URL.createObjectURL(new Blob([`
          class TraceCapture extends AudioWorkletProcessor {
            process(inputs) {
              const channel = inputs[0]?.[0];
              if (channel) {
                const output = new ArrayBuffer(channel.length * 2);
                const pcm = new DataView(output);
                for (let i=0; i<channel.length; i++) {
                  const sample = Math.max(-1,Math.min(1,channel[i]));
                  pcm.setInt16(i*2,sample * (sample < 0 ? 32768 : 32767),true);
                }
                this.port.postMessage(output,[output]);
              }
              return true;
            }
          }
          registerProcessor('trace-capture',TraceCapture);
        `],{type:'text/javascript'}));
        await context.audioWorklet.addModule(url);
        const capture = new AudioWorkletNode(context,'trace-capture');
        const source = context.createMediaStreamSource(microphone);
        const silence = context.createGain();
        silence.gain.value = 0;
        source.connect(capture).connect(silence).connect(context.destination);
        finishLocal = async () => {
          finishLocal = undefined;
          clearTimeout(timer);
          microphone.getTracks().forEach(track => track.stop());
          button.disabled = true;
          setListening(false);
          $('send').disabled = true;
          try {
            await context.close();
            say('Transcribing on this device…');
            const response = await fetch('/voice',{
              method:'POST', headers:{'Content-Type':'application/octet-stream'},
              body:new Blob(chunks), signal:AbortSignal.timeout(20000)
            });
            const result = await response.json();
            if (!response.ok) {
              say((typeof result.detail==='string' ? result.detail : 'Local dictation failed.')+windowsHelp,true);
            } else if (startRevision === revision) {
              addTranscript(result.text);
              say('Review the transcript before sending.');
              prompt.focus();
            } else {
              say('');
            }
          } catch {
            say('Local transcription did not finish. Try a shorter recording.'+windowsHelp,true);
          } finally {
            button.disabled = false;
            $('send').disabled = false;
          }
        };
        capture.port.onmessage = event => {
          if (!finishLocal) return;
          const remaining = maxSamples - size;
          const chunk = event.data.slice(0,remaining*2);
          size += chunk.byteLength/2;
          chunks.push(chunk);
          if (size >= maxSamples) finishLocal();
        };
        timer = setTimeout(() => finishLocal?.(),20000);
        setListening(true);
        say('Recording on this device. Press the mic again to stop.');
      } catch (error) {
        microphone?.getTracks().forEach(track => track.stop());
        if (context && context.state !== 'closed') await context.close();
        const message = {
          NotAllowedError:'Microphone permission was denied. Allow access for this site.',
          NotFoundError:'No microphone was found. Connect one and try again.',
          NotReadableError:'The microphone is busy or unavailable.',
        }[error.name] || 'This browser could not start local recording.';
        say(message+windowsHelp,true);
        setListening(false);
      } finally {
        if (url) URL.revokeObjectURL(url);
        button.disabled = false;
      }
    }
    button.addEventListener('click', async () => {
      if (finishLocal) {
        await finishLocal();
        return;
      }
      if (recognition) {
        recognition.stop();
        return;
      }
      if (Audio && navigator.mediaDevices?.getUserMedia && localVoice) {
        await recordLocally();
        return;
      }
      const Speech = window.SpeechRecognition || window.webkitSpeechRecognition;
      if (!Speech) {
        say('This browser does not support dictation.'+windowsHelp,true);
        return;
      }
      failed = false;
      const session = new Speech();
      recognition = session;
      session.lang = document.documentElement.lang || 'en';
      session.interimResults = false;
      session.onstart = () => say('Listening…');
      session.onresult = event => {
        const parts = [];
        for (let index=event.resultIndex; index<event.results.length; index++) {
          const row = event.results[index];
          if (row.isFinal) parts.push(row[0].transcript.trim());
        }
        addTranscript(parts.join(' '));
      };
      session.onerror = event => {
        failed = true;
        const message = {
          'not-allowed':'Microphone permission was denied. Allow access for this site.',
          'service-not-allowed':'This browser blocks its speech recognition service.',
          'audio-capture':'No usable microphone was found.',
          'network':'The browser’s speech service could not connect.',
          'no-speech':'No speech was recognized. Speak a little closer to the microphone.',
        }[event.error] || 'The browser could not complete dictation.';
        say(message+windowsHelp,true);
      };
      session.onend = () => {
        recognition = undefined;
        setListening(false);
        if (!failed) say('Dictation ended. Review your text before sending.');
      };
      try {
        session.start();
        setListening(true);
        say('Waiting for the microphone…');
      } catch {
        recognition = undefined;
        setListening(false);
        say('Could not start the microphone.'+windowsHelp,true);
      }
    });
  }

  async function loadModels() {
    const picker = $('model');
    try {
      const response = await fetch('/models');
      if (!response.ok) throw Error('Model choices unavailable');
      const config = await response.json();
      liveModels = config.live;
      const choices = [...config.options, {id:'offline',label:'Offline analysis'}];
      for (const {id,label} of choices) modelNames.set(id,label);
      picker.replaceChildren(...choices.map(({id,label}) => {
        const option = make('option',label);
        option.value = id;
        option.disabled = !liveModels && id !== 'offline';
        return option;
      }));
      const saved = localStorage.getItem('traceit-model');
      // The server's default: its configured model when a key is set, otherwise Offline analysis.
      const fallback = modelNames.has(config.default) ? config.default : 'offline';
      picker.value = modelNames.has(saved) && (liveModels || saved==='offline') ? saved : fallback;
      if (!liveModels) $('model-note').textContent = 'Live models need a LiteLLM key.';
      picker.title = liveModels ? 'Live models are billed to the LiteLLM key; Offline analysis is free.' : '';
    } catch {
      $('model-note').textContent = 'Using the server default.';
    }
  }

  function selectTab(name, focus = false) {
    for (const tab of tabNames) {
      const button = $('tab-' + tab);
      const selected = name === tab;
      button.setAttribute('aria-selected', String(selected));
      button.tabIndex = selected ? 0 : -1;
      $('pane-' + tab).classList.toggle('hidden', !selected);
      if (selected && focus) button.focus();
    }
  }

  function revealInspector() {
    toggleInspector(true);
  }

  function resetReview() {
    const empty = make('div', undefined, 'empty');
    empty.append(make('strong', 'Evaluate an account edit'),
      make('p', 'Ask about a specific edit, or choose one from the edit timeline.'));
    $('review').replaceChildren(empty);
  }
  function binding() {
    return {client_id:clientInput.value.trim(),session_id:sessionInput.value.trim()};
  }
  function path(scope, suffix='') {
    return '/sessions/'+encodeURIComponent(scope.session_id)+suffix+'?client_id='+encodeURIComponent(scope.client_id);
  }
  // Evidence key -> readable label, sent by the server with each answer.
  const sourceLabels = new Map();
  function learnSources(final) {
    for (const [key,label] of Object.entries(final?.sources || {})) sourceLabels.set(key,label);
  }
  function citation(id, scope) {
    const label = sourceLabels.get(id);
    const btn = make('button', undefined, 'cite');
    btn.type = 'button';
    btn.append(make('span', label || id));
    btn.title = (label ? label+' · ' : '')+'evidence '+id;
    btn.setAttribute('aria-label', 'Inspect source: '+(label || id));
    btn.addEventListener('click', () => showEvidence(id, scope));
    return btn;
  }
  const numberFormat = new Intl.NumberFormat(undefined,{maximumFractionDigits:4});
  function cell(value) {
    if (value === null || value === undefined) return '—';
    if (typeof value === 'number') return numberFormat.format(value);
    return String(value);
  }
  function humanize(key) {
    const text = key.replace(/_/g,' ').replace(/\s+/g,' ').trim();
    return text.charAt(0).toUpperCase()+text.slice(1);
  }
  // Ads enums as the Ads UI writes them: TARGET_CPA -> Target CPA, MAXIMIZE_CLICKS -> Maximize clicks.
  const acronyms = new Set(['cpa','cpc','cpm','roas','ga4','url','id']);
  function prettyEnum(text) {
    return String(text ?? '').replace(/\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+\b|\b[A-Z]{4,}\b/g, word => {
      const parts = word.toLowerCase().split('_').map(part => acronyms.has(part) ? part.toUpperCase() : part);
      const joined = parts.join(' ');
      return acronyms.has(parts[0].toLowerCase()) ? joined : joined.charAt(0).toUpperCase()+joined.slice(1);
    });
  }
  const timeFormat = new Intl.DateTimeFormat(undefined,{month:'short',day:'numeric',hour:'2-digit',minute:'2-digit',hourCycle:'h23',timeZone:'UTC'});
  function formatTime(stamp) {
    const time = new Date(stamp);
    return Number.isNaN(time.getTime()) ? String(stamp) : timeFormat.format(time)+' UTC';
  }
  const dayFormat = new Intl.DateTimeFormat(undefined,{month:'short',day:'numeric',timeZone:'UTC'});
  function formatDay(iso) {
    const day = new Date(iso+'T00:00:00Z');
    return Number.isNaN(day.getTime()) ? String(iso) : dayFormat.format(day);
  }
  function table(headers, rows, cls='data') {
    const node = make('table',undefined,cls);
    const head = make('thead'), headRow = make('tr');
    headRow.append(...headers.map(h => make('th',h)));
    head.append(headRow);
    const body = make('tbody');
    for (const row of rows) {
      const tr = make('tr');
      tr.append(...row.map((value,index) => {
        const td = make('td',cell(value));
        if (typeof value === 'number') td.className = 'num';
        return td;
      }));
      body.append(tr);
    }
    node.append(head,body);
    return node;
  }
  // Sandboxed results, shown exactly as returned: baseline/current pairs side by side, the rest as a list.
  function analysisCard(analysis, scope) {
    const card = make('figure',undefined,'analysis');
    const head = make('figcaption');
    head.append(make('span','Sandboxed analysis','eyebrow'),make('strong',analysis.question || 'Custom analysis'));
    card.append(head);
    const result = analysis.result;
    if (Array.isArray(result)) {
      const keys = [...new Set(result.flatMap(row => Object.keys(row)))];
      card.append(table(keys.map(humanize),result.map(row => keys.map(k => row[k]))));
    } else {
      const keys = Object.keys(result);
      const pairs = [], used = new Set();
      for (const key of keys) {
        if (!/baseline/.test(key)) continue;
        const partner = key.replace('baseline','current');
        if (partner !== key && partner in result) {
          pairs.push([humanize(key.replace(/_?baseline_?/,' ')), result[key], result[partner]]);
          used.add(key); used.add(partner);
        }
      }
      if (pairs.length) card.append(table(['Metric','Baseline','Current'],pairs));
      const rest = keys.filter(k => !used.has(k)).map(k => [humanize(k),result[k]]);
      if (rest.length) card.append(table(['Metric','Value'],rest,'data compact'));
    }
    const foot = make('div',undefined,'analysis-foot');
    const code = make('button','View code and rows','link');
    code.type = 'button';
    code.addEventListener('click',() => showEvidence(analysis.source,scope));
    foot.append(citation(analysis.source,scope),code);
    card.append(foot);
    return card;
  }
  function textWithCitations(node, text, scope, seen) {
    for (const part of text.split(/(\[[a-f0-9]{12}\]|\*\*[^*]+\*\*)/g)) {
      if (/^\[[a-f0-9]{12}\]$/.test(part)) {
        if (!seen?.has(part)) node.append(citation(part.slice(1,-1),scope));
        seen?.add(part);
      }
      else if (part.startsWith('**') && part.endsWith('**')) node.append(make('strong',part.slice(2,-2)));
      else node.append(document.createTextNode(part));
    }
  }
  // Every plausible cause, labelled, with the evidence behind it. Decided causes first;
  // the ones this data cannot settle fold away. A follow-up that checked the same causes starts closed.
  const verdictOrder = ['supported','ruled out','cannot be determined'];
  let lastCausesKey = '';
  function causeRow(item, scope) {
    const row = make('li');
    const verdict = make('span',item.label,'verdict-chip');
    verdict.dataset.label = item.label.replace(/\s+/g,'-');
    const body = make('div');
    body.append(make('strong',item.cause),make('p',item.reason));
    const refs = make('div',undefined,'cause-refs');
    refs.append(...item.sources.slice(0,2).map(id => citation(id,scope)));
    body.append(refs);
    row.append(verdict,body);
    return row;
  }
  function causesCard(causes, scope) {
    const card = make('details',undefined,'causes');
    const key = JSON.stringify(causes.map(c => [c.cause,c.label]));
    const repeated = key === lastCausesKey;
    lastCausesKey = key;
    card.open = !repeated;
    const sorted = [...causes].sort((a,b) => verdictOrder.indexOf(a.label)-verdictOrder.indexOf(b.label));
    const open = sorted.filter(c => c.label === 'cannot be determined');
    const decided = sorted.filter(c => c.label !== 'cannot be determined');
    const counts = verdictOrder
      .map(label => [label, causes.filter(c => c.label===label).length]).filter(([,n]) => n);
    const summary = make('summary');
    summary.append(make('span',repeated ? 'Causes checked · same as the previous answer' : 'Causes checked','eyebrow'),
      make('span',counts.map(([label,n]) => n+' '+label).join(' · '),'causes-count'));
    card.append(summary);
    if (decided.length) {
      const list = make('ul');
      list.append(...decided.map(item => causeRow(item,scope)));
      card.append(list);
    }
    if (open.length) {
      const more = make('details',undefined,'causes-more');
      more.open = !decided.length;
      more.append(make('summary',open.length+(open.length===1 ? ' cause' : ' causes')+' this data cannot settle'));
      const list = make('ul');
      list.append(...open.map(item => causeRow(item,scope)));
      more.append(list);
      card.append(more);
    }
    return card;
  }
  function publicCard(pub) {
    // Public web results, kept apart from the client's data: separate card, labelled, no figures from it.
    const card = make('section',undefined,'public-card');
    const head = make('div',undefined,'public-head');
    head.append(make('span','Public context','eyebrow'),make('span','Not client data','public-tag'));
    card.append(head,make('p',pub.status+' · Query: '+pub.query,'public-query'));
    if (pub.results?.length) {
      const list = make('ul');
      for (const item of pub.results) {
        const li = make('li');
        let url = null;
        try { url = new URL(item.link); } catch { /* not a link */ }
        if (url && (url.protocol === 'https:' || url.protocol === 'http:')) {
          const a = make('a',item.title || url.hostname);
          a.href = url.href; a.target = '_blank'; a.rel = 'noopener noreferrer';
          li.append(a,make('span',url.hostname,'public-host'));
        } else li.append(make('strong',item.title || 'Result'));
        if (item.snippet) li.append(make('p',item.snippet));
        list.append(li);
      }
      card.append(list);
    }
    return card;
  }
  function plain(text) {
    return text.replace(/\s*\[[a-f0-9]{12}\]/g,'').replace(/\*\*/g,'').trim();
  }
  function message(text, role, scope, summary, final) {
    const article = make('article',undefined,'message '+role);
    function paragraph(block, cls, seen) {
      const p=make('p',undefined,cls);
      textWithCitations(p,block,scope,seen);
      return p;
    }
    const blocks = text.split('\n\n');
    const takeawayIndex = blocks.indexOf('**What to tell the client**');
    if (role==='assistant' && summary) {
      const seen = new Set();
      const head = make('header',undefined,'answer-head');
      head.append(make('span',final?.review ? 'Cause review' : 'Finding','eyebrow'),make('span',String(summary.periods || '').replace(/\d{4}-\d{2}-\d{2}/g,formatDay),'answer-period'));
      // A question built on a wrong premise is corrected before anything else is shown.
      if (summary.premise) article.append(paragraph(summary.premise,'answer-premise',seen));
      article.append(head,paragraph(summary.headline,'answer-headline',seen),paragraph(summary.detail,'answer-detail',seen));
      const analysisId = summary.focus?.startsWith('**Custom analysis') && summary.focus.match(/\[([a-f0-9]{12})\]/)?.[1];
      const analysis = analysisId && final?.analyses?.find(item => item.source === analysisId);
      if (analysis) article.append(analysisCard(analysis,scope));
      else if (summary.focus?.startsWith('**Public context') && final?.public) article.append(publicCard(final.public));
      else if (summary.focus) article.append(paragraph(summary.focus,'answer-detail',seen));
      if (final?.causes?.length) article.append(causesCard(final.causes,scope));
      const takeaway = make('section',undefined,'takeaway');
      const label = make('div',undefined,'takeaway-head');
      const copy = make('button','Copy','link');
      copy.type = 'button';
      copy.addEventListener('click', async () => {
        try {
          await navigator.clipboard.writeText(plain(summary.takeaway));
          copy.textContent = 'Copied';
        } catch { copy.textContent = 'Copy failed'; }
        setTimeout(() => { copy.textContent = 'Copy'; }, 1600);
      });
      label.append(make('span','What to tell the client','eyebrow'),copy);
      takeaway.append(label,paragraph(summary.takeaway,undefined,seen));
      article.append(takeaway);
      const details = make('details',undefined,'answer-details');
      const checks = blocks.filter(block => block.startsWith('**')).length;
      details.append(make('summary','Full investigation · '+checks+' checks'),...blocks.map(block => paragraph(block)));
      article.append(details);
    } else if (role==='assistant' && takeawayIndex>=3) {
      const main = blocks.slice(0,3);
      const extra = blocks.slice(3,takeawayIndex);
      const reviewIndex = extra.findIndex(block => block.startsWith('**Cause Review'));
      if (reviewIndex>=0) main.push(...extra.splice(reviewIndex,1));
      article.append(...main.map(block => paragraph(block)));
      const takeaway = make('div',undefined,'takeaway');
      takeaway.append(...blocks.slice(takeawayIndex).map(block => paragraph(block)));
      article.append(takeaway);
      if (extra.length) {
        const details = make('details',undefined,'answer-details');
        details.append(make('summary','Investigation details'),...extra.map(block => paragraph(block)));
        article.append(details);
      }
    } else {
      if (role==='user') article.append(make('span','Question','eyebrow'));
      article.append(...blocks.map(block => paragraph(block)));
    }
    $('starter').classList.add('hidden');
    $('workspace').classList.add('is-active');
    $('messages').append(article);
    return article;
  }
  function jump(element, block='nearest') {
    if (!element) return;
    const behavior = matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth';
    element.scrollIntoView({block,behavior});
  }
  function showScope(scope) {
    $('scope-chip').textContent = scope.client_id ? 'Client · '+scope.client_id : '';
  }
  async function showEvidence(id, scope) {
    markGuide('evidence');
    const panel = $('evidence');
    panel.dataset.selected = id;
    toggleInspector(true);
    selectTab('evidence', true);
    panel.replaceChildren(make('p','Loading '+(sourceLabels.get(id) || id)+'…','muted'));
    try {
      const response=await fetch(path(scope,'/evidence/'+id));
      if (!response.ok) throw Error('Source unavailable.');
      const data=await response.json();
      if (panel.dataset.selected!==id) return;
      const q=data.query;
      const head=make('header',undefined,'source-head');
      head.append(make('span',q.dataset==='analysis' ? 'Sandboxed analysis' : 'Tool query','eyebrow'),
        make('h3',sourceLabels.get(id) || q.file),make('code','evidence '+id,'source-id'));
      const facts=make('dl',undefined,'facts');
      const filters=Object.entries({campaign_type:q.campaign_type,campaign_id:q.campaign_id,
        session_source:q.session_source,session_medium:q.session_medium}).filter(([,v]) => v!==null && v!==undefined);
      const rows=[
        ['Source',q.dataset==='analysis' ? 'run_analysis · isolated Python' : q.file],
        ['Client',q.client_id],
        q.account_field ? [q.account_field.replace(/_/g,' '),q.account_id] : null,
        ['Period',q.start+' → '+q.end],
        filters.length ? ['Filters',filters.map(([k,v]) => k+' = '+v).join(' · ')] : null,
        ['Rows',data.rows.length.toLocaleString()],
      ].filter(Boolean);
      for (const [term,value] of rows) facts.append(make('dt',term),make('dd',String(value)));
      panel.replaceChildren(head,facts);
      if (data.comparison?.source_ids.includes(id)) {
        const figures=data.comparison.figures;
        const block=make('section',undefined,'source-block');
        block.append(make('h4','Verified campaign contributions'),make('p',data.comparison.method,'method'));
        if (figures.contributions?.length) {
          block.append(table(['Campaign','Contribution / conv.'],
            [...figures.contributions.map(c => [c.name,c.contribution]),['Unexplained remainder',figures.remainder]]));
        }
        panel.append(block);
      }
      if (q.code) {
        const block=make('section',undefined,'source-block');
        block.append(make('h4','Executed code'),make('p',q.verification,'method'));
        const pre=make('pre',undefined,'code');
        for (const line of q.code.replace(/\n+$/,'').split('\n')) pre.append(make('span',line,'line'));
        block.append(pre);
        if (q.selections?.length) {
          block.append(make('h4','Rows read through select()'),
            table(['Dataset','Period','Filters','Rows'],q.selections.map(s => [s.dataset,
              (s.start || 'first')+' → '+(s.end || 'last'),
              Object.entries(s.filters).map(([k,v]) => k+'='+(Array.isArray(v) ? v.join('/') : v)).join(', ') || '—',
              s.row_count])));
        }
        panel.append(block);
      }
      if (data.rows.length) {
        const records=make('details',undefined,'source-block');
        records.open=q.dataset!=='analysis';
        const preferred=['row_id','change_event_id','date','local_date','timestamp_utc','campaign_name','keyword','device',
          'session_source','session_medium','landing_page','change_type','old_value','new_value',
          'cost','clicks','impressions','conversions','sessions','key_event_conversions','purchase_revenue','dataset'];
        const present=new Set(data.rows.flatMap(row => Object.keys(row)));
        const columns=preferred.filter(key => present.has(key)).slice(0,8);
        const shown=data.rows.slice(0,200);
        records.append(make('summary','Source records · '+data.rows.length.toLocaleString()),
          table(columns.map(humanize),shown.map(row => columns.map(key => row[key])),'data records'));
        if (data.rows.length>shown.length) records.append(make('p','First '+shown.length+' rows shown. All rows are in the raw record below.','method'));
        panel.append(records);
      }
      const raw=make('details',undefined,'source-block raw');
      raw.append(make('summary','Raw query, figures and rows (JSON)'),
        make('pre',JSON.stringify({query:q,figures:data.figures,rows:data.rows},null,2)));
      panel.append(raw);
    } catch (error) {
      if (panel.dataset.selected===id) panel.replaceChildren(make('p',error.message,'empty'));
    }
  }
  // Campaign figures for the full days before and after the edit, as the server computed them.
  async function beforeAfter(review, scope, panel) {
    const ids = review.before_after || [];
    if (!ids.length) return;
    const block = make('section',undefined,'before-after');
    block.append(make('h3','Campaign before and after the edit'),make('p','Loading the two windows…','muted'));
    panel.querySelector('.verdict-reason')?.before(block);
    try {
      const windows = await Promise.all(ids.map(async id => {
        const response = await fetch(path(scope,'/evidence/'+id));
        if (!response.ok) throw Error('unavailable');
        return [id, await response.json()];
      }));
      if (panel.dataset.event !== review.event.change_event_id) return;
      const money = new Intl.NumberFormat(undefined,{minimumFractionDigits:2,maximumFractionDigits:2});
      const whole = new Intl.NumberFormat(undefined,{maximumFractionDigits:1});
      const pct = new Intl.NumberFormat(undefined,{style:'percent',maximumFractionDigits:2});
      const fmt = (value, format) => Number.isFinite(value) ? format.format(value) : '—';
      const days = q => Math.round((new Date(q.end)-new Date(q.start))/864e5)+1;
      const rows = windows.map(([,data]) => {
        const t = data.figures?.total || {}, q = data.query;
        const label = (new Date(q.start) < new Date(review.event_day) ? 'Before · ' : 'After · ')
          + (q.start===q.end ? formatDay(q.start) : formatDay(q.start)+'–'+formatDay(q.end)) + ' ('+days(q)+'d)';
        return [label, fmt(t.cpa,money), fmt(t.cpc,money), fmt(t.cvr,pct), fmt(t.conversions,whole), fmt(t.cost,money)];
      });
      const grid = table(['Window','CPA','CPC','Conv. rate','Conv.','Cost'],rows,'data compact');
      const refs = make('div',undefined,'cause-refs');
      refs.append(...windows.map(([id]) => citation(id,scope)));
      block.replaceChildren(make('h3','Campaign before and after the edit'),grid,refs,
        make('p','Full days only; the edit day is excluded. A short window and conversion lag make this a timing check, not proof.','method'));
    } catch {
      block.replaceChildren(make('h3','Campaign before and after the edit'),
        make('p','The before and after figures could not be loaded. Open the sources under Checks to see them.','empty'));
    }
  }
  function describeEvent(event) {
    return event.resource_name+' · '+prettyEnum(event.change_type).toLowerCase()+', '+formatTime(event.timestamp_utc);
  }
  function showReview(review, scope, timeline=[]) {
    if (!review) return;
    const panel=$('review'), event=review.event;
    panel.dataset.verdict=review.verdict.replace(/\s+/g,'-');
    panel.dataset.event=event.change_event_id;
    panel.replaceChildren(make('h3',event.resource_name),Object.assign(make('div',review.verdict,'verdict'),{title:'Verdict'}),
      make('p',prettyEnum(event.old_value)+' → '+prettyEnum(event.new_value),'edit-change'),
      make('p',prettyEnum(event.change_type)+' · '+formatTime(event.timestamp_utc),'muted'),
      make('p',review.reason,'section verdict-reason'));
    beforeAfter(review,scope,panel);
    for (const check of review.checks) {
      const item=make('div',undefined,'check');
      item.append(make('h3',check.label));
      for (const id of check.evidence) {
        const line=make('div');
        line.append(citation(id,scope),make('small',check.activity?.[id] || 'Saved evidence'));
        item.append(line);
      }
      panel.append(item);
    }
    if (review.overlap.length) {
      const known = new Map(timeline.map(item => [item.change_event_id,item]));
      const names = review.overlap.map(id => known.has(id) ? describeEvent(known.get(id)) : id);
      const other = make('div',undefined,'section');
      const list = make('ul',undefined,'overlap');
      list.append(...names.map(name => make('li',name)));
      other.append(make('h3','Other edits in the same week'),list);
      panel.append(other);
    }
    const finish=make('div',undefined,'section');
    finish.append(make('h3','What would change the verdict'),make('p',review.what_would_change));
    panel.append(finish);
  }
  // The verified comparison renders inside the answer it belongs to, once per distinct comparison.
  let lastComparisonKey = '';
  function showComparison(article, comparison, currency, periods='') {
    const figures = comparison?.figures;
    if (!article || !Number.isFinite(figures?.baseline?.cpa) || !Number.isFinite(figures?.current?.cpa)) return;
    const key = JSON.stringify([periods,figures.baseline.cpa,figures.current.cpa,comparison.source_ids]);
    if (key === lastComparisonKey) return;
    lastComparisonKey = key;
    const area = make('section',undefined,'summary');
    area.setAttribute('aria-label','Verified Search CPA comparison');
    const format = new Intl.NumberFormat(undefined, {minimumFractionDigits:2,maximumFractionDigits:2,signDisplay:'negative'});
    const signed = new Intl.NumberFormat(undefined, {minimumFractionDigits:2,maximumFractionDigits:2,signDisplay:'exceptZero'});
    const money = value => [currency,format.format(value)].filter(Boolean).join(' ');
    const head = make('header',undefined,'summary-head');
    const title = make('div');
    // The answer headline above already states both CPAs; the card names what it breaks down.
    title.append(make('h3','Where the change in cost per conversion came from'));
    const stats = make('dl',undefined,'summary-stats');
    const delta = Number.isFinite(figures.delta) ? signed.format(figures.delta) : '—';
    const pct = Number.isFinite(figures.percent) ? ' ('+signed.format(figures.percent)+'%)' : '';
    stats.append(make('dt','Change'),make('dd',delta+pct,'num'),
      make('dt','Campaigns'),make('dd',String(figures.contributions.length),'num'),
      make('dt','Remainder'),make('dd',Number.isFinite(figures.remainder) ? format.format(figures.remainder) : '—','num'));
    head.append(title,stats);
    const scene = buildWaterfall(figures,currency);
    scene.setAttribute('role','img');
    const steps = figures.contributions.map(c => c.name+' '+signed.format(c.contribution));
    if (Number.isFinite(figures.remainder) && Math.abs(figures.remainder) >= 0.005) steps.push('not explained by campaign '+signed.format(figures.remainder));
    scene.setAttribute('aria-label','Waterfall: baseline CPA '+money(figures.baseline.cpa)+'; '+steps.join('; ')+'; current CPA '+money(figures.current.cpa)+'.');
    // On narrow columns the 3D labels are too small to read; this list carries the same figures there.
    const list = make('ol',undefined,'wf-list');
    list.setAttribute('aria-hidden','true');
    const listRows = [['Baseline CPA',money(figures.baseline.cpa),'base'],
      ...figures.contributions.map(c => [c.name,signed.format(c.contribution),c.contribution >= 0 ? 'up' : 'down'])];
    if (Number.isFinite(figures.remainder) && Math.abs(figures.remainder) >= 0.005) listRows.push(['Remainder',signed.format(figures.remainder),'rest']);
    listRows.push(['Current CPA',money(figures.current.cpa),'current']);
    list.append(...listRows.map(([name,value,kind]) => {
      const item = make('li');
      item.dataset.kind = kind;
      item.append(make('span',name),make('span',value,'num'));
      return item;
    }));
    const legend = make('p','Each step is a campaign’s measured contribution per conversion; the steps and the remainder add up to the change. Values from the verified comparison.','summary-note');
    const sources = make('div',undefined,'summary-sources');
    for (const id of comparison.source_ids) sources.append(citation(id,scopeOf()));
    area.replaceChildren(head,scene,list,legend,sources);
    const anchor = article.querySelector('.answer-detail') || article.querySelector('p');
    if (anchor) anchor.after(area); else article.append(area);
    reveal(area);
    refreshMotion?.();
  }
  let refreshMotion;
  let currentScope;
  const scopeOf = () => currentScope || binding();
  function display(final,scope,addMessage=true) {
    let article = $('messages').lastElementChild;
    if (addMessage) {
      learnSources(final);
      article = message(final.text,'assistant',scope,final.summary,final);
      article.classList.add('answer-arrival');
    }
    showReview(final.review,scope,final.timeline);
    $('followup-actions').classList.remove('hidden');
    if (final.review) {
      selectTab('review');
      if (addMessage) revealInspector();
    } else if (final.timeline.length && addMessage) {
      selectTab('timeline');
    }
    const currency = final.text.match(/\b([A-Z]{3}) [\d,.]+ → \1 [\d,.]+/)?.[1];
    showComparison(article,final.comparison,currency,final.summary?.periods || '');
    if (addMessage) jump(article,'start');
    if (final.report_saved) {
      $('download').classList.remove('hidden');
      $('download').href=path(scope,'/report');
      showReportReview(null);
    }
    if (final.comparison?.figures?.delta !== null && final.comparison?.figures?.delta !== undefined) {
      $('reproduce').classList.remove('hidden');
      $('reproduce').href=path(scope,'/reproduce');
    }
    suggestEdit(final.timeline,scope);
    $('timeline-empty').classList.toggle('hidden',Boolean(final.timeline.length));
    $('timeline').replaceChildren(...final.timeline.map(event => {
      const card=make('article',undefined,'event');
      const button=make('button','Test this explanation');
      button.addEventListener('click',() => send('Test this explanation for '+event.resource_name,event.change_event_id,scope));
      card.append(make('strong',event.resource_name+' · '+prettyEnum(event.change_type).toLowerCase()),
        make('small',formatTime(event.timestamp_utc)),make('div',prettyEnum(event.old_value)+' → '+prettyEnum(event.new_value)),button);
      return card;
    }));
  }
  // Offer a review of a real edit, most likely to matter first: tracking, then bidding, then budget, then newest.
  const rank = event => event.resource_type==='CONVERSION_ACTION' || /COUNTING|ATTRIBUTION|CONVERSION|TRACKING|TAG/.test(event.change_type) ? 0
    : /BID/.test(event.change_type) ? 1 : /BUDGET/.test(event.change_type) ? 2 : 3;
  function suggestEdit(events,scope) {
    const button=$('tuesday');
    const edit=[...events].sort((a,b) => rank(a)-rank(b) || b.timestamp_utc.localeCompare(a.timestamp_utc))[0];
    button.classList.toggle('hidden',!edit);
    if (!edit) return;
    const day=new Date(edit.timestamp_utc).toLocaleDateString(undefined,{month:'short',day:'numeric',timeZone:'UTC'});
    const kind=edit.change_type.replaceAll('_',' ').toLowerCase();
    button.textContent='Review the '+day+' '+kind+' edit';
    button.onclick=() => send('Was it the '+kind+' change on '+day+' ('+edit.resource_name+')?',edit.change_event_id,scope);
  }
  function remember(scope) {
    localStorage.setItem('investigation-client',scope.client_id);
    localStorage.setItem('investigation-session',scope.session_id);
  }
  // Recent investigations live in this browser only: the server never lists sessions across clients.
  function recentList() {
    try { return JSON.parse(localStorage.getItem('traceit-recent')) || []; } catch { return []; }
  }
  function noteRecent(scope, question) {
    const same = item => item.client_id===scope.client_id && item.session_id===scope.session_id;
    const old = recentList().find(same);
    const entry = {...scope, title:old?.title || question.slice(0,80), at:Date.now()};
    localStorage.setItem('traceit-recent',JSON.stringify([entry,...recentList().filter(item => !same(item))].slice(0,8)));
    renderRecent();
  }
  function renderRecent() {
    const items = recentList();
    $('recent-wrap').classList.toggle('hidden',!items.length);
    $('recent').replaceChildren(...items.map(item => {
      const row = make('li');
      const button = make('button',undefined,'recent-item');
      button.type = 'button';
      const current = currentScope && item.client_id===currentScope.client_id && item.session_id===currentScope.session_id;
      if (current) button.setAttribute('aria-current','true');
      button.append(make('span',item.title,'recent-question'),
        make('span',item.client_id+' · '+new Date(item.at).toLocaleDateString(undefined,{month:'short',day:'numeric'}),'recent-meta'));
      button.onclick = () => {
        clientInput.value = item.client_id;
        sessionInput.value = item.session_id;
        $('open').click();
      };
      row.append(button);
      return row;
    }));
  }
  function setBusy(busy) {
    $('status').toggleAttribute('data-busy',busy);
    $('stop').hidden = !busy;
  }
  // Stop: ignore the rest of the stream, and ask the server to end the run without saving it.
  $('stop').onclick = async () => {
    if (!inflight) return;
    revision++;
    const scope = currentScope, asked = inflight;
    inflight = null;
    setBusy(false);
    $('status').textContent = 'Stopping…';
    try {
      await fetch(path(scope,'/stop'),{method:'POST'});
      asked.append(make('p','Stopped. Nothing from this run was saved.','redirected'));
      $('status').textContent = '';
    } catch { $('status').textContent = 'Could not reach the server to stop the run.'; }
    $('prompt').focus();
  };
  // Real spend on the LiteLLM key, as the proxy reports it.
  async function refreshBudget() {
    const chip = $('spend-chip');
    try {
      const data = await (await fetch('/budget')).json();
      chip.classList.toggle('hidden', !data.available);
      if (!data.available) return;
      const used = data.max_budget ? data.spend/data.max_budget : 0;
      chip.textContent = 'LLM $'+data.spend.toFixed(2)+(data.max_budget ? ' / $'+data.max_budget.toFixed(0) : '');
      chip.style.setProperty('--used', Math.min(1, used));
      chip.title = 'Spend on the LiteLLM key, reported by the proxy. Live calls stop with $'
        + data.reserve.toFixed(2) + ' left.';
    } catch { chip.classList.add('hidden'); }
  }
  let inflight = null;
  async function send(text,event_id,scope=binding()) {
    if (!text.trim()) return;
    const latest=++revision;
    const model=$('model').value || undefined;
    remember(scope);
    currentScope = scope;
    showScope(scope);
    noteRecent(scope,text);
    // A message sent while another runs takes over; say so on the question it replaced.
    if (inflight) inflight.append(make('p','Redirected: your next message took over this investigation.','redirected'));
    const followup = Boolean(document.querySelector('#messages .message.assistant'));
    const asked = message(text,'user',scope);
    inflight = asked;
    jump(asked,'end');
    $('status').textContent='Starting investigation…';
    setBusy(true);
    try {
      const response=await fetch('/chat',{method:'POST',headers:{'Content-Type':'application/json'},
        body:JSON.stringify({...scope,message:text,event_id,model})});
      if (!response.body || !response.headers.get('content-type')?.includes('ndjson')) throw Error('Request failed.');
      const reader=response.body.pipeThrough(new TextDecoderStream()).getReader();
      let pending='';
      for (;;) {
        const {value,done}=await reader.read();
        if (done) break;
        pending+=value;
        const lines=pending.split('\n');
        pending=lines.pop();
        for (const line of lines) {
          if (latest!==revision || !line) continue;
          const result=JSON.parse(line);
          if (result.type==='final') {
            display(result,scope);
            markGuide('investigate');
            if (followup) markGuide('followup');
            const modelLabel = result.model_used && (modelNames.get(result.model_used) || result.model_used);
            const cost = result.llm_cost !== null && result.llm_cost !== undefined
              ? ' · '+result.llm_calls+' LLM call'+(result.llm_calls===1 ? '' : 's')+', $'+result.llm_cost.toFixed(4) : '';
            refreshBudget();
            const repair = (result.llm_steps || []).find(step => step.purpose === 'repair');
            const repairNote = repair ? ' · code repaired by '+(modelNames.get(repair.model) || repair.model) : '';
            $('status').textContent = modelLabel ? 'Investigation saved · '+modelLabel+cost+repairNote
              : model === 'offline' ? 'Investigation saved · Offline analysis'
              : liveModels ? 'Investigation saved with offline analysis · Live planner unavailable: '+(result.planner_note || 'no reason given')+'.'
              : 'Investigation saved.';
          } else if (result.type==='reply') {
            jump(message(result.text,'assistant',scope),'end');
            $('status').textContent='';
          } else if (['refused','error'].includes(result.type)) {
            if (result.type==='refused') markGuide('refusal');
            jump(message(result.text,'error',scope),'end');
            $('status').textContent='';
          } else $('status').textContent=result.text;
        }
      }
    } catch {
      if (latest===revision) {
        $('status').textContent='';
        const failed = message('The investigation did not finish. TraceIT could not reach the server, or the response was cut off. Check that the server is running, then retry.','error',scope);
        const retry = make('button','Retry this question');
        retry.type = 'button';
        retry.addEventListener('click',() => { failed.remove(); send(text,event_id,scope); });
        failed.append(retry);
        jump(failed,'end');
      }
    }
    finally {
      if (latest===revision) {
        setBusy(false);
        inflight = null;
      }
    }
  }
  // lookup: the user asked for this session by ID (Open session). Otherwise only sessions this browser has
  // used are fetched, so a brand-new session ID does not cost a request that can only answer 404.
  async function restore(lookup=false) {
    const latest=++revision, scope=binding();
    currentScope = scope;
    showScope(scope);
    sourceLabels.clear();
    remember(scope);
    $('messages').replaceChildren();
    $('workspace').classList.remove('is-active');
    $('followup-actions').classList.add('hidden');
    toggleInspector(false);
    $('starter').classList.remove('hidden');
    lastComparisonKey = '';
    lastCausesKey = '';
    resetReview();
    selectTab('review');
    $('timeline').replaceChildren();
    $('timeline-empty').classList.remove('hidden');
    delete $('evidence').dataset.selected;
    $('evidence').replaceChildren(make('p','Select a citation in chat or Cause Review to inspect its calculation and source records.','empty'));
    $('download').classList.add('hidden');
    $('reproduce').classList.add('hidden');
    $('report-review').classList.add('hidden');
    $('status').textContent='';
    setBusy(false);
    inflight = null;
    renderRecent();
    const known = recentList().some(item => item.client_id===scope.client_id && item.session_id===scope.session_id);
    if (!lookup && !known) return;
    try {
      const response=await fetch(path(scope));
      if (latest!==revision) return;
      if (response.status===404) return;
      if (!response.ok) throw Error('Permission refused for this session.');
      const data=await response.json();
      for (const row of data.messages) {
        if (row.role==='assistant') {
          const final=JSON.parse(row.content);
          if (final.type==='reply') { message(final.text,'assistant',scope); continue; }
          if (final.type==='stopped') { $('messages').lastElementChild?.append(make('p',final.text,'redirected')); continue; }
          learnSources(final);
          message(final.text,'assistant',scope,final.summary,final);
          display(final,scope,false);
        } else message(row.content,'user',scope);
      }
      if (data.report) showReportReview(data.report_review);
      if (data.messages.length) jump($('messages').lastElementChild,'end');
    } catch (error) { if (latest===revision) $('status').textContent=error.message; }
  }
  // Report review: a named person approves or sends back the exact draft; the server keeps the record.
  function showReportReview(review) {
    const form = $('report-review');
    form.classList.remove('hidden');
    form.dataset.state = review ? review.decision : 'pending';
    $('review-state').textContent = !review ? 'Review status: Pending approval. Nothing goes to the client until a reviewer approves this draft.'
      : review.decision === 'approved' ? 'Approved by '+review.reviewer+', '+review.at+'. The downloaded draft carries this record.'
      : 'Changes requested by '+review.reviewer+', '+review.at+(review.note ? ': '+review.note.replace(/[.!?]+$/,'') : '')+'. Ask for a new draft when ready.';
  }
  $('report-review').addEventListener('submit',async event => {
    event.preventDefault();
    const decision = event.submitter?.value;
    const scope = scopeOf();
    if (!decision || !scope) return;
    if (decision === 'changes_requested' && !$('review-note').value.trim()) {
      $('review-state').textContent = 'Say what should change in the note, then request changes.';
      $('review-note').focus();
      return;
    }
    const response = await fetch('/sessions/'+encodeURIComponent(scope.session_id)+'/report/review',{method:'POST',
      headers:{'Content-Type':'application/json'},
      body:JSON.stringify({client_id:scope.client_id,decision,reviewer:$('reviewer').value,note:$('review-note').value})});
    if (!response.ok) { $('review-state').textContent = 'The review was not saved. Try again.'; return; }
    $('review-note').value = '';
    showReportReview((await response.json()).review);
  });
  $('compose').addEventListener('submit',event => {
    event.preventDefault();
    if ($('send').disabled) return;
    const text=$('prompt').value;
    $('prompt').value='';
    $('voice-status').textContent='';
    send(text);
  });
  $('prompt').addEventListener('keydown',event => {
    if (event.key==='Enter' && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      $('compose').requestSubmit();
    }
  });
  // Agency view: every client's verified week, most urgent first; one click opens a scoped investigation.
  async function loadBoard() {
    try {
      const response = await fetch('/board');
      if (!response.ok) return;
      const {clients} = await response.json();
      $('board').classList.remove('hidden');
      if (!clients.length) { $('board-rows').replaceChildren(make('li','No clients yet. Add one with your exports.','board-note')); return; }
      $('board-rows').replaceChildren(...clients.map(row => {
        const item = make('li', undefined, 'board-row');
        if (row.urgency <= 2) item.dataset.urgent = '';
        const who = make('div', undefined, 'board-client');
        const change = row.percent === null || row.percent === undefined ? ''
          : ' · '+(row.percent > 0 ? '+' : '')+row.percent.toFixed(1)+'%';
        who.append(make('strong', row.name+change), make('span', row.reason));
        const open = make('button', 'Investigate', 'board-open');
        open.type = 'button';
        open.dataset.slot = 'button';
        open.className = $('draft').className;
        open.setAttribute('aria-label', 'Investigate '+row.name);
        open.addEventListener('click', () => {
          clientInput.value = row.client_id;
          sessionInput.value = crypto.randomUUID().slice(0,12);
          restore();
          send('Why did Search cost per conversion rise last week, and what should I tell the client?');
        });
        item.append(make('span', row.status, 'board-status'), who, open);
        return item;
      }));
      $('live-client').replaceChildren(...clients.map(row => {
        const option = make('option', row.name);
        option.value = row.client_id;
        return option;
      }));
      $('board').classList.remove('hidden');
    } catch { /* The board is optional; the chat works without it. */ }
  }
  loadBoard();
  // Live data plan: what TraceIT would send to Google for this client. The server sends nothing.
  async function showLivePlan() {
    const client = $('live-client').value;
    if (!client) return;
    const body = $('live-body');
    const response = await fetch('/live/plan?client_id='+encodeURIComponent(client));
    if (!response.ok) { body.replaceChildren(make('p','No configuration for this client.')); return; }
    const plan = await response.json();
    const state = make('p', plan.active ? 'Live mode is on for this server.'
      : plan.ready ? 'Credentials are set. Start TraceIT with TRACEIT_SOURCE=google to read these live.'
      : 'Only credentials are missing. Everything after the request (validation, scope checks, verification, the answer) is the same code that runs on the fixtures.', 'live-state');
    state.dataset.ready = String(plan.ready);
    const parts = [state, make('p', 'Window: '+plan.window[0]+' to '+plan.window[1]+', the last 28 full days in the client’s timezone.')];
    if (plan.missing.length) {
      parts.push(make('h3','Needed'));
      const list = make('ul');
      list.append(...plan.missing.map(item => {
        const li = make('li');
        li.append(make('code', item.name), document.createTextNode(': '+item.what));
        return li;
      }));
      parts.push(list);
    }
    parts.push(make('h3','Requests, one per file'));
    for (const request of plan.requests) {
      const card = make('div', undefined, 'live-request');
      const head = make('p');
      head.append(make('strong', request.file), document.createTextNode(' · '+request.api+' · '+request.method+' '+request.url));
      card.append(head, make('pre', request.body.query || JSON.stringify(request.body, null, 2)));
      parts.push(card);
    }
    parts.push(make('h3','Known limits'));
    const limits = make('ul');
    limits.append(...plan.limits.map(text => make('li', text)));
    parts.push(limits);
    body.replaceChildren(...parts);
  }
  // Add a client: convert and check the files, show what was found, add only on confirm.
  const IMPORT_FIELDS = ['client_id','client_name','currency','timezone','google_ads_customer_id','ga4_property'];
  let importToken = null, importFiles = [];
  $('add-client').addEventListener('click', () => {
    const open = $('importer').classList.toggle('hidden') === false;
    $('add-client').setAttribute('aria-expanded', String(open));
    if (open) $('imp-client_id').focus();
  });
  const pickFiles = files => {
    importFiles = [...files];
    importToken = null;
    $('import-confirm').classList.add('hidden');
    $('drop-text').textContent = importFiles.length ? importFiles.map(f => f.name).join(', ') : 'Choose or drop files';
  };
  $('import-files').addEventListener('change', event => pickFiles(event.target.files));
  for (const name of ['dragenter','dragover']) $('drop').addEventListener(name, event => { event.preventDefault(); $('drop').dataset.over = ''; });
  for (const name of ['dragleave','drop']) $('drop').addEventListener(name, () => delete $('drop').dataset.over);
  $('drop').addEventListener('drop', event => { event.preventDefault(); pickFiles(event.dataTransfer.files); });
  const base64 = file => new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result).split(',')[1] || '');
    reader.onerror = () => reject(reader.error);
    reader.readAsDataURL(file);
  });
  $('importer').addEventListener('submit', async event => {
    event.preventDefault();
    const out = $('import-result');
    if (!importFiles.length) { out.replaceChildren(make('p','Choose the files first.','import-error')); return; }
    out.replaceChildren(make('p','Checking…'));
    const client = Object.fromEntries(IMPORT_FIELDS.map(key => [key, $('imp-'+key).value.trim()]));
    const files = await Promise.all(importFiles.map(async file => ({name:file.name, content:await base64(file)})));
    const response = await fetch('/imports/preview',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({client, files})});
    const result = response.ok ? await response.json() : {ok:false, error:'The upload was too large or malformed.'};
    if (!result.ok) { out.replaceChildren(make('p','Not added: '+result.error,'import-error')); return; }
    importToken = result.token;
    for (const key of IMPORT_FIELDS) if (!$('imp-'+key).value) $('imp-'+key).value = result.client[key] || '';
    const row = result.row;
    const headline = make('p');
    headline.append(make('strong', result.client.client_name+' ('+result.client.client_id+'): '+row.status), document.createTextNode('. '+row.reason+'.'));
    const files_ = make('table');
    const head = make('tr'); head.append(...['File','From','Rows','Dates'].map(t => make('th', t)));
    files_.append(head, ...result.files.map(f => {
      const tr = make('tr');
      tr.append(make('td', f.file), make('td', f.source), make('td', String(f.rows)), make('td', f.first ? f.first+' to '+f.last : '—'));
      return tr;
    }));
    const notes = make('ul');
    notes.append(...[...result.checks, ...result.warnings].map(text => make('li', text)));
    const parts = [headline, files_, notes];
    if (row.takeaway) parts.push(make('p', 'Preview of the answer: '+row.takeaway));
    out.replaceChildren(...parts);
    $('import-confirm').classList.remove('hidden');
  });
  $('import-confirm').addEventListener('click', async () => {
    if (!importToken) return;
    const response = await fetch('/imports/'+importToken+'/confirm',{method:'POST'});
    const out = $('import-result');
    if (!response.ok) { out.replaceChildren(make('p','Not added: '+((await response.json()).detail || 'try again')+'.','import-error')); return; }
    const {client_id} = await response.json();
    importToken = null;
    $('import-confirm').classList.add('hidden');
    out.replaceChildren(make('p','Added '+client_id+'. It is on the board above; select Investigate to start.'));
    loadBoard();
  });
  $('live-plan').addEventListener('toggle', () => { if ($('live-plan').open) showLivePlan(); });
  $('live-client').addEventListener('change', showLivePlan);
  $('sample').onclick=()=>send('Why did Search cost per conversion rise last week, and what should I tell the client?');
  $('draft').onclick=()=>send('Draft the explanation for this week’s client report.');
  $('open').onclick=() => {
    $('settings').open=false;
    restore(true);
  };
  $('new-session').onclick=() => {
    sessionInput.value=crypto.randomUUID().slice(0,12);
    $('settings').open=false;
    restore();  // a fresh ID has nothing to look up on the server
    $('prompt').focus();
  };
  $('toggle-inspector').onclick=() => {
    toggleInspector($('sidebar').classList.contains('hidden'));
  };
  $('close-inspector').onclick=() => toggleInspector(false,true);
  document.addEventListener('keydown',event => {
    if (event.key!=='Escape') return;
    if ($('settings').open) {
      $('settings').open=false;
      $('settings').querySelector('summary').focus();
    } else if (!$('sidebar').classList.contains('hidden')) {
      toggleInspector(false,true);
    }
  });
  document.addEventListener('click',event => {
    if (!$('settings').contains(event.target)) $('settings').open=false;
  });
  $('model').addEventListener('change',event => localStorage.setItem('traceit-model',event.target.value));
  for (const [index,name] of tabNames.entries()) {
    const tab = $('tab-' + name);
    tab.addEventListener('click', () => selectTab(name));
    tab.addEventListener('keydown', event => {
      const count = tabNames.length;
      const destinations = {ArrowLeft:(index+count-1)%count,ArrowRight:(index+1)%count,Home:0,End:count-1};
      if (!(event.key in destinations)) return;
      event.preventDefault();
      selectTab(tabNames[destinations[event.key]],true);
    });
  }
  refreshMotion = initMotion();
  refreshBudget();
  restore();
  loadModels();
  configureDictation();
}
