// The React shell owns the controls. This module handles the streamed DOM and browser APIs.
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
      picker.value = modelNames.has(saved) && (liveModels || saved==='offline') ? saved : config.default;
      if (!liveModels) $('model-note').textContent = 'Live models need a LiteLLM key.';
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
      make('p', 'Ask about Tuesday’s bidding change or choose an edit from the timeline.'));
    $('review').replaceChildren(empty);
  }
  function binding() {
    return {client_id:clientInput.value.trim(),session_id:sessionInput.value.trim()};
  }
  function path(scope, suffix='') {
    return '/sessions/'+encodeURIComponent(scope.session_id)+suffix+'?client_id='+encodeURIComponent(scope.client_id);
  }
  function citation(id, scope) {
    const btn = make('button', id, 'cite');
    btn.title = 'Inspect evidence '+id;
    btn.addEventListener('click', () => showEvidence(id, scope));
    return btn;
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
  function message(text, role, scope, summary) {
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
      article.append(paragraph(summary.headline,'answer-headline',seen),
        make('p',summary.periods,'answer-period'),paragraph(summary.detail,undefined,seen));
      if (summary.focus) article.append(paragraph(summary.focus,undefined,seen));
      const takeaway = make('div',undefined,'takeaway');
      takeaway.append(paragraph('**What to tell the client**'),paragraph(summary.takeaway,undefined,seen));
      article.append(takeaway);
      const details = make('details',undefined,'answer-details');
      details.append(make('summary','Investigation details'),...blocks.map(block => paragraph(block)));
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
      article.append(...blocks.map(block => paragraph(block)));
    }
    $('starter').classList.add('hidden');
    $('workspace').classList.add('is-active');
    $('messages').append(article);
    return article;
  }
  function jump(element) {
    const behavior = matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth';
    element.scrollIntoView({block:'nearest',behavior});
  }
  async function showEvidence(id, scope) {
    const panel = $('evidence');
    panel.dataset.selected = id;
    toggleInspector(true);
    selectTab('evidence', true);
    panel.replaceChildren(make('h3','Source evidence'),make('p','Loading '+id+'…'));
    try {
      const response=await fetch(path(scope,'/evidence/'+id));
      if (!response.ok) throw Error('Source unavailable.');
      const data=await response.json();
      if (panel.dataset.selected!==id) return;
      const q=data.query;
      panel.replaceChildren(make('h3',q.file),make('p',q.start+' → '+q.end,'muted'),
        make('p',data.rows.length+' matching source records','muted'));
      if (data.comparison?.source_ids.includes(id)) {
        panel.append(make('p',data.comparison.method));
        const calculation=make('details');
        calculation.append(make('summary','Verified campaign contributions'),
          make('pre',JSON.stringify(data.comparison.figures,null,2)));
        panel.append(calculation);
      }
      if (q.code) {
        panel.append(make('p',q.verification));
        const code=make('details');
        code.open=true;
        code.append(make('summary','Executed code (isolated sandbox)'),make('pre',q.code));
        const inputs=make('details');
        inputs.append(make('summary','Scoped inputs and filters'),make('pre',JSON.stringify(q.selections,null,2)));
        panel.append(code,inputs);
      }
      for (const [label,value] of [['Query and exact filters',q],['Computed metrics',data.figures],['Original source records',data.rows]]) {
        const details=make('details');
        details.open=label==='Query and exact filters';
        details.append(make('summary',label),make('pre',JSON.stringify(value,null,2)));
        panel.append(details);
      }
    } catch (error) {
      if (panel.dataset.selected===id) panel.replaceChildren(make('p',error.message,'empty'));
    }
  }
  function showReview(review, scope) {
    if (!review) return;
    const panel=$('review'), event=review.event;
    panel.replaceChildren(make('h3',event.resource_name),make('div',review.verdict,'verdict'),
      make('p',event.old_value+' → '+event.new_value),
      make('p',event.timestamp_utc+' · '+event.change_event_id,'muted'),
      make('p','Affected scope: '+review.scope+(review.campaign_id?' · campaign '+review.campaign_id:'')),
      make('p',review.reason,'section'));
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
      panel.append(make('p','Other edits in the current window: '+review.overlap.join(', '),'muted'));
    }
    const finish=make('div',undefined,'section');
    finish.append(make('h3','What would change the verdict'),make('p',review.what_would_change));
    panel.append(finish);
  }
  function showComparison(comparison, currency) {
    const area = $('comparison');
    const figures = comparison?.figures;
    if (!Number.isFinite(figures?.baseline?.cpa) || !Number.isFinite(figures?.current?.cpa)) {
      area.classList.add('hidden');
      return;
    }
    const values = [figures.baseline.cpa, figures.current.cpa];
    const max = Math.max(...values, 1);
    const format = new Intl.NumberFormat(undefined, {minimumFractionDigits:2,maximumFractionDigits:2});
    area.replaceChildren(make('h2','Search cost per conversion'));
    for (const [index,value] of values.entries()) {
      const row = make('div',undefined,index ? 'metric current' : 'metric');
      const bar = make('div',undefined,'bar');
      const fill = make('span');
      bar.setAttribute('aria-hidden','true');
      fill.style.width = Math.max(0, value/max*100) + '%';
      bar.append(fill);
      row.append(make('span',index ? 'Current period' : 'Baseline period'),bar,
        make('b',[currency,format.format(value)].filter(Boolean).join(' ')));
      area.append(row);
    }
    area.classList.remove('hidden');
  }
  function display(final,scope,addMessage=true) {
    if (addMessage) {
      const article = message(final.text,'assistant',scope,final.summary);
      article.classList.add('answer-arrival');
      $('messages').scrollTop = article.offsetTop - $('messages').offsetTop;
    }
    showReview(final.review,scope);
    $('followup-actions').classList.remove('hidden');
    if (final.review) {
      selectTab('review');
      if (addMessage) revealInspector();
    } else if (final.timeline.length && addMessage) {
      selectTab('timeline');
    }
    const currency = final.text.match(/\b([A-Z]{3}) [\d,.]+ → \1 [\d,.]+/)?.[1];
    showComparison(final.comparison,currency);
    if (final.report_saved) {
      $('download').classList.remove('hidden');
      $('download').href=path(scope,'/report');
    }
    $('timeline-empty').classList.toggle('hidden',Boolean(final.timeline.length));
    $('timeline').replaceChildren(...final.timeline.map(event => {
      const card=make('article',undefined,'event');
      const button=make('button','Test this explanation');
      button.addEventListener('click',() => send('Test this explanation for '+event.resource_name,event.change_event_id,scope));
      card.append(make('strong',event.resource_name+' · '+event.change_type.replaceAll('_',' ').toLowerCase()),
        make('small',event.timestamp_utc),make('div',event.old_value+' → '+event.new_value),button);
      return card;
    }));
  }
  function remember(scope) {
    localStorage.setItem('investigation-client',scope.client_id);
    localStorage.setItem('investigation-session',scope.session_id);
  }
  async function send(text,event_id,scope=binding()) {
    if (!text.trim()) return;
    const latest=++revision;
    const model=$('model').value || undefined;
    remember(scope);
    message(text,'user',scope);
    $('messages').scrollTop = $('messages').scrollHeight;
    $('status').textContent='Starting investigation…';
    $('status').setAttribute('data-busy','');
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
            const modelLabel = result.model_used && (modelNames.get(result.model_used) || result.model_used);
            $('status').textContent = modelLabel ? 'Investigation saved · '+modelLabel
              : model === 'offline' ? 'Investigation saved · Offline analysis'
              : liveModels ? 'Investigation saved · Live planner unavailable' : 'Investigation saved.';
          } else if (['refused','error'].includes(result.type)) {
            message(result.text,'error',scope);
            $('messages').scrollTop = $('messages').scrollHeight;
            $('status').textContent='';
          } else $('status').textContent=result.text;
        }
      }
    } catch (error) { if (latest===revision) $('status').textContent=error.message; }
    finally { if (latest===revision) $('status').removeAttribute('data-busy'); }
  }
  async function restore() {
    const latest=++revision, scope=binding();
    remember(scope);
    $('messages').replaceChildren();
    $('workspace').classList.remove('is-active');
    $('followup-actions').classList.add('hidden');
    toggleInspector(false);
    $('starter').classList.remove('hidden');
    $('comparison').classList.add('hidden');
    resetReview();
    selectTab('review');
    $('timeline').replaceChildren();
    $('timeline-empty').classList.remove('hidden');
    delete $('evidence').dataset.selected;
    $('evidence').replaceChildren(make('p','Select a citation in chat or Cause Review to inspect its calculation and source records.','empty'));
    $('download').classList.add('hidden');
    $('status').textContent='';
    $('status').removeAttribute('data-busy');
    try {
      const response=await fetch(path(scope));
      if (latest!==revision) return;
      if (response.status===404) return;
      if (!response.ok) throw Error('Permission refused for this session.');
      const data=await response.json();
      for (const row of data.messages) {
        if (row.role==='assistant') {
          const final=JSON.parse(row.content);
          message(final.text,'assistant',scope,final.summary);
          display(final,scope,false);
        } else message(row.content,'user',scope);
      }
      $('messages').scrollTop = $('messages').scrollHeight;
    } catch (error) { if (latest===revision) $('status').textContent=error.message; }
  }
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
  $('sample').onclick=()=>send('Why did Search cost per conversion rise last week, and what should I tell the client?');
  $('tuesday').onclick=()=>send('Was it Tuesday’s bidding change?');
  $('draft').onclick=()=>send('Draft the explanation for this week’s client report.');
  $('open').onclick=() => {
    $('settings').open=false;
    restore();
  };
  $('new-session').onclick=() => {
    sessionInput.value=crypto.randomUUID().slice(0,12);
    $('open').click();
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
  restore();
  loadModels();
  configureDictation();
}
