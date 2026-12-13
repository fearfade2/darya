const $ = (id) => document.getElementById(id);
let currentPage = 'overview', state, contacts = [], selectedContact = null, previewHistory = [], telegramEditing = false, showArchive = false;
let toastTimer, refreshRunning = false;
let websiteJobId = null;
const titles = {overview:'Обзор',character:'Характер и голос',behavior:'Поведение и фото',websites:'Сайты и объявления',contacts:'Диалоги',memory:'Память',tasks:'Планы',connections:'Подключения',events:'Журнал действий',access:'Доступ',gifts:'Подарки',hermes:'Hermes и задачи',media:'Медиатека'};
const behaviorChecks=['natural_enabled','split_replies','reactions_enabled','presence_enabled','vision_enabled',
  'group_enabled','group_public_requests_enabled','group_auto_reply_enabled'];
const behaviorNumbers=['typing_cps','read_delay_min','read_delay_max','reply_delay_min','reply_delay_max','burst_window','presence_interval_min','presence_interval_max','presence_duration_min','presence_duration_max'];
titles.telegram='Telegram и инициатива';
titles.publications='Источники и посты';
function behaviorInput(key){return $(key.replaceAll('_','-'));}
async function saveBehavior(){
  const values={};
  for(const key of behaviorChecks)values[key]=behaviorInput(key).checked;
  for(const key of behaviorNumbers)values[key]=Number(behaviorInput(key).value);
  values.vision_model=$('vision-model').value.trim();values.group_aliases=$('group-aliases').value.trim();
  await api('/settings','PATCH',values);Object.assign(state.settings,values);
}

function node(tag, text, className) {
  const element = document.createElement(tag);
  if (text !== undefined) element.textContent = text;
  if (className) element.className = className;
  return element;
}
function toast(text, error = false) {
  clearTimeout(toastTimer);
  $('toast').textContent = text;
  $('toast').classList.toggle('error', error);
  $('toast').hidden = false;
  toastTimer = setTimeout(() => $('toast').hidden = true, error ? 8000 : 4000);
}
async function api(path, method = 'GET', body) {
  const response = await fetch('/api' + path, {
    method, credentials:'same-origin', headers: {'Content-Type':'application/json'},
    ...(method !== 'GET' ? {body:JSON.stringify(body ?? {})} : {})
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    if (response.status === 401 && path !== '/login') showLogin();
    const detail = typeof data.detail === 'string' ? data.detail : 'Проверь заполненные поля';
    throw new Error(detail || 'Не удалось выполнить действие');
  }
  return data;
}
async function busy(button, work) {
  if (button?.disabled) return;
  const controls = button?.form ? [...button.form.querySelectorAll('button')] : [button].filter(Boolean);
  controls.forEach(control => control.disabled = true);
  if (button) button.setAttribute('aria-busy', 'true');
  try { return await work(); }
  catch (error) { toast(error.message || 'Сервер не ответил', true); }
  finally { controls.forEach(control => control.disabled = false); button?.removeAttribute('aria-busy'); if(button?.form === $('telegram-code-form'))updateResendButton(); }
}
function showLogin() {
  document.querySelectorAll('dialog[open]').forEach(dialog=>dialog.close());
  menuOpen(false);
  $('login-password').type='password';
  $('peek').setAttribute('aria-pressed','false');
  $('peek').setAttribute('aria-label','Показать пароль');
  if(previewHistory.length) clearPreview();
  $('toast').hidden=true;
  $('preview-input').value='';
  selectedContact = null;
  $('contact-filter').value='';
  $('login-screen').hidden=false;
  $('app-shell').hidden=true;
  document.title='Дарья · Вход';
}
function showApp() { $('login-screen').hidden=true; $('app-shell').hidden=false; }
function date(value) { return new Date(value * 1000).toLocaleString('ru-RU', {day:'numeric',month:'short',hour:'2-digit',minute:'2-digit'}); }
function bubble(text, role, created) {
  const item = node('div', undefined, 'bubble ' + role);
  item.append(node('span', text));
  if (created) item.append(node('small', date(created), 'bubble-time'));
  return item;
}
async function page(name) {
  if (!Object.hasOwn(titles, name)) name = 'overview';
  currentPage = name;
  if (!location.hash) history.replaceState(null,'','#'+name);
  else if (location.hash !== '#'+name) history.pushState(null,'','#'+name);
  document.title = titles[name] + ' · Дарья';
  window.scrollTo(0,0);
  document.querySelectorAll('.page').forEach(el => el.classList.toggle('active', el.id === 'page-' + name));
  document.querySelectorAll('[data-page]').forEach(el => {el.classList.toggle('active', el.dataset.page === name);el.setAttribute('aria-current', el.dataset.page === name ? 'page' : 'false');});
  $('breadcrumb').textContent = titles[name];
  const activeLink=document.querySelector('.nav-item.active');
  if(activeLink && !matchMedia('(max-width:900px)').matches)activeLink.scrollIntoView({block:'nearest'});
  menuOpen(false);
  if (name==='overview') { renderOverview(); await recentEvents(); }
  try {
    if (name === 'contacts' || name === 'memory' || name === 'tasks') await loadContacts();
    if (name === 'tasks') await loadTasks();
    if (name === 'events') await loadEvents();
    if (name === 'memory') await loadMemory();
    if (name === 'gifts') {await loadContacts();await loadGifts();}
    if (name === 'hermes') await loadHermes();
    if (name === 'websites') await loadWebsiteJob(true);
    if (name === 'media') {await loadContacts();await loadMedia();}
    if (name === 'telegram') await loadTelegramPage(true);
    if (name === 'publications') await loadPublications(true);
  } catch(error) { toast(error.message, true); }
}
document.querySelectorAll('[data-page]').forEach(button => button.addEventListener('click', () => page(button.dataset.page)));
$('menu').addEventListener('click', () => menuOpen(!$('sidebar').classList.contains('open')));
$('shade').onclick=()=>menuOpen(false);
$('peek').onclick=()=>{
  const visible=$('login-password').type==='password';
  $('login-password').type=visible?'text':'password';
  $('peek').setAttribute('aria-pressed',String(visible));
  $('peek').setAttribute('aria-label',visible?'Скрыть пароль':'Показать пароль');
};
addEventListener('popstate',()=>{if(!$('app-shell').hidden)page(location.hash.slice(1)||'overview')});
$('login-form').addEventListener('submit', async event => {
  event.preventDefault();
  $('login-error').textContent = '';
  const button = event.submitter;
  button.disabled = true;
  try {
    await api('/login','POST',{password:$('login-password').value});
    $('login-password').value = '';
    await initialize();
  } catch(error) { $('login-error').textContent = error.message; }
  finally { button.disabled = false; }
});
$('logout').addEventListener('click', () => busy($('logout'), async () => {await api('/logout','POST');showLogin();}));

function applyStatus(initial = false) {
  const running = state.settings.enabled;
  $('enabled').checked = running;
  $('run-caption').textContent = running ? 'Дарья включена' : 'На паузе';
  $('run-label').textContent = running ? 'Готова к разговору' : 'На паузе';
  $('status-dot').classList.toggle('running', running && state.telegram.connected);
  $('side-state').textContent = state.telegram.name || 'Дарья';
  if (!state.telegram.connected) $('run-label').textContent='Telegram отключён';
  renderOverview();
  $('nav-contact-count').textContent = state.counts.contacts;
  $('nav-task-count').textContent = state.counts.pending;
  $('footer-counts').textContent = `${state.counts.messages} сообщений · ${state.counts.memories} воспоминаний`;
  $('ai-state').textContent = state.ai.status || (state.ai.configured ? 'Ключ добавлен' : 'Не подключён');
  $('ai-key-hint').textContent = (state.ai.primary_configured ?? state.ai.configured) ? 'Ключ уже сохранён. Оставь поле пустым, чтобы сохранить его' : 'Ключ хранится на сервере и не возвращается в браузер';
  updateAiFallbackStatus();
  const tg = telegramEditing ? 'disconnected' : state.telegram.state;
  $('tg-state').textContent = ({connected:'Подключён',code:'Ожидает код',password:'Проверка пароля',qr:'Вход по QR-коду'})[tg] || 'Не подключён';
  $('telegram-connected').hidden = tg !== 'connected';
  $('telegram-form').hidden = ['connected','code','password','qr'].includes(tg);
  $('telegram-code-form').hidden = tg !== 'code';
  $('telegram-password-form').hidden = tg !== 'password';
  $('telegram-qr').hidden = tg !== 'qr';
  $('telegram-name').textContent = state.telegram.name;
  const guard = state.telegram.session_guard || {};
  const guardLabel = $('telegram-session-guard');
  guardLabel.hidden = !guard.state || guard.state === 'unconfigured';
  guardLabel.textContent = guard.state === 'protected'
    ? `Защита входов включена. Доверенных сессий: ${guard.trusted_count}. Новые посторонние сессии завершаются автоматически.`
    : guard.error || 'Защита входов ожидает подключения Telegram.';
  $('telegram-api-hash-hint').textContent = state.telegram.has_credentials ? 'API Hash уже сохранён. Оставь поле пустым, если API ID тот же.' : 'Получается вместе с API ID на my.telegram.org/apps';
  const login = state.telegram.login || {};
  const deliveryHints = {
    telegram:'Telegram отправил код в служебный чат «Telegram» на подключённых устройствах этого аккаунта.',
    sms:'Telegram выбрал SMS. Проверь сообщения на телефоне с этим номером.',
    call:'Telegram выбрал телефонный звонок. Код продиктуют при звонке.',
    flash_call:'Telegram выбрал короткий звонок. Код — номер входящего звонка.',
    missed_call:'Telegram выбрал пропущенный звонок. Введи последние цифры номера звонка.',
    email:`Telegram выбрал email${login.email_hint ? ': '+login.email_hint : ''}. Проверь почту и папку «Спам».`,
    sms_word:'Telegram выбрал SMS со словом. Введи слово из сообщения.',
    sms_phrase:'Telegram выбрал SMS с фразой. Введи фразу из сообщения.',
    fragment:'Telegram выбрал доставку через Fragment. Проверь сообщения для своего номера на Fragment.',
  };
  $('telegram-code-hint').textContent = (deliveryHints[login.channel] || 'Telegram принял запрос кода. Проверь служебный чат Telegram и SMS.') + (login.phone_hint ? ` Номер: ${login.phone_hint}.` : '') + ' Код для my.telegram.org здесь не подходит.';
  $('telegram-code').inputMode = ['sms_word','sms_phrase'].includes(login.channel) ? 'text' : 'numeric';
  updateResendButton();
  updateQrView();
  if (initial) {
    const s = state.settings;
    for(const input of document.querySelectorAll('[data-voice]')){
      const value=s[input.dataset.voice];
      if(input.type==='checkbox')input.checked=!!value;
      else input.value=value;
      input.dataset.saved=String(value);
    }
    $('persona').value = s.persona;
    $('voice-persona').value = s.voice_persona;
    $('proactive-enabled').checked = s.proactive_enabled;
    ['proactive-hours','quiet-start','quiet-end','timezone','hourly-limit','daily-limit','min-interval'].forEach((id, i) => $(id).value = s[['proactive_hours','quiet_start','quiet_end','timezone','hourly_limit','daily_contact_limit','min_interval'][i]]);
    $('ai-base-url').value = s.ai_base_url;
    $('ai-model').value = s.ai_model;
    $('ai-fallback-enabled').checked = s.ai_fallback_enabled !== false;
    renderAiFallbacks();
    $('image-enabled').checked = s.image_generation_enabled !== false;
    $('image-base-url').value = s.image_generation_base_url || '';
    $('image-model').value = s.image_generation_model || '';
    $('image-api-mode').value = s.image_generation_api_mode || 'images';
    $('image-fallback-enabled').checked = s.image_generation_fallback_enabled !== false;
    renderImageFallbacks();
    $('ai-provider').value = s.ai_base_url.includes('deepseek.com') ? 'deepseek' : s.ai_base_url.includes('openrouter.ai') ? 'openrouter' : 'custom';
    $('telegram-api-id').value = state.telegram.api_id || '';
    updateCharacterCount();
    updateVoiceCharacterCount();
    populateModels(s.ai_models||[]);
    $('gifts-enabled').checked=s.gifts_enabled;
    $('gift-autonomous-enabled').checked=!!s.gift_autonomous_enabled;
    $('gift-max-price').value=s.gift_max_price;
    $('gift-monthly-budget').value=s.gift_monthly_budget;
    $('gift-interval').value=s.gift_interval_hours;
    $('gift-check').value=s.gift_check_hours;
    $('hermes-enabled').checked=s.hermes_enabled;
    $('brightdata-enabled').checked=!!s.brightdata_enabled;
    $('owner-id').value=s.owner_id;
    $('agent-rounds').value=s.agent_max_rounds;
    for(const key of behaviorChecks)behaviorInput(key).checked=!!s[key];
    for(const key of behaviorNumbers)behaviorInput(key).value=s[key];
    $('vision-model').value=s.vision_model||'';$('group-aliases').value=s.group_aliases||'';
  }
  updateGiftPolicyStatus();
  const imageState=state.image_generation;
  $('image-state').textContent = !imageState?.enabled ? 'Выключена' : imageState.configured ?
    `Подключена${imageState.fallback_enabled&&imageState.fallback_count?` · резервов: ${imageState.fallback_count}`:''}` : 'Впиши модель и сохрани подключение';
}
async function refresh() {
  if (refreshRunning || $('app-shell').hidden || document.hidden) return;
  refreshRunning = true;
  try {
    state = await api('/status'); applyStatus();
    if (currentPage === 'overview') await recentEvents();
    if (currentPage === 'contacts') {await loadContacts();if (selectedContact) await loadConversation(true);}
    if (currentPage === 'tasks') await loadTasks();
    if (currentPage === 'hermes') await loadHermes();
    if (currentPage === 'websites') await loadWebsiteJob();
    if (currentPage === 'telegram') await loadTelegramPage(false);
    if (currentPage === 'publications') await loadPublications(false);
  } catch(error) {
    if(currentPage==='overview') showOffline();
  }
  finally {refreshRunning = false;}
}
async function initialize() {
  state=await api('/status');
  applyStatus(true);
  showApp();
  await page(location.hash.slice(1)||'overview');
}
$('enabled').addEventListener('change', async () => {
  const enabled = $('enabled').checked;
  $('enabled').disabled = true;
  try {await api('/settings','PATCH',{enabled});state.settings.enabled=enabled;applyStatus();toast(enabled?'Дарья включена':'Дарья на паузе');}
  catch(error){$('enabled').checked=!enabled;toast(error.message,true);}
  finally{$('enabled').disabled=false;}
});
function updateCharacterCount() {$('persona-length').textContent=`${$('persona').value.length.toLocaleString('ru-RU')} символов`;}
$('persona').addEventListener('input', () => {updateCharacterCount();$('character-state').textContent='Есть изменения';});
function updateVoiceCharacterCount() {$('voice-persona-length').textContent=`${$('voice-persona').value.length.toLocaleString('ru-RU')} символов`;}
$('voice-persona').addEventListener('input', () => {updateVoiceCharacterCount();$('voice-character-state').textContent='Есть изменения';});
$('voice-character-form').addEventListener('submit', event => {
  event.preventDefault();busy(event.submitter,async()=>{
    const voice_persona=$('voice-persona').value;
    await api('/settings','PATCH',{voice_persona});
    state.settings.voice_persona=voice_persona;$('voice-character-state').textContent='Сохранено';toast('Голосовой характер сохранён');
  });
});
$('behavior-form').addEventListener('submit',event=>{event.preventDefault();busy(event.submitter,async()=>{await saveBehavior();toast('Поведение сохранено');});});
$('test-vision').addEventListener('click',()=>busy($('test-vision'),async()=>{
  await saveBehavior();$('vision-test-state').textContent='Рассматривает тестовое изображение…';
  try{const result=await api('/ai/vision-test','POST');$('vision-test-state').textContent='Фото распознано: '+result.answer;toast('Дарья видит изображения');}
  catch(error){$('vision-test-state').textContent=error.message;throw error;}
}));
function websiteValues(){return {url:$('website-url').value.trim(),max_items:Number($('website-max').value),pages:Number($('website-pages').value)};}
function renderWebsite(data){
  $('website-state').textContent=data.blocked?data.error:`Прочитано ${data.pages} стр. · найдено ${data.items.length} записей`;
  const results=$('website-results');results.replaceChildren();results.hidden=false;
  results.append(node('h2',data.title||'Результат'));
  if(!data.items.length)results.append(node('p',data.blocked?data.error:data.text||'На странице не найдено объявлений'));
  for(const item of data.items){const row=node('div',undefined,'website-item');const link=node('a',item.title);link.href=item.url;link.target='_blank';link.rel='noopener noreferrer';row.append(link,node('span',[item.price,item.location].filter(Boolean).join(' · '),'hint'));if(item.description)row.append(node('p',item.description));results.append(row);}
  $('website-download').hidden=!data.filename;
  if(data.filename)$('website-download').href=`/api/media/${encodeURIComponent(data.filename)}/download`;
  if(data.warning)results.append(node('p',data.warning,'hint'));
}
async function loadWebsiteJob(restore=false){
  if(!websiteJobId&&!restore)return;
  const jobs=await api('/websites/jobs');
  const job=websiteJobId?jobs.find(item=>item.id===websiteJobId):jobs[0];
  if(!job)return;
  websiteJobId=job.id;
  if(job.status==='completed'&&job.data)renderWebsite(job.data);
  else if(['failed','interrupted'].includes(job.status)){
    $('website-state').textContent=job.result||'Сбор прерван';$('website-download').hidden=true;
  }else{
    $('website-state').textContent=`Собирает объявления · задача ${job.id}. Обычно это занимает 1–3 минуты. Результат появится здесь автоматически.`;
    $('website-download').hidden=true;
  }
}
$('brightdata-enabled').addEventListener('change',async()=>{
  const input=$('brightdata-enabled'),value=input.checked;input.disabled=true;
  try{await api('/settings','PATCH',{brightdata_enabled:value});state.settings.brightdata_enabled=value;toast(value?'Bright Data включён':'Bright Data выключен');}
  catch(error){input.checked=!value;toast(error.message,true);}
  finally{input.disabled=false;}
});
$('website-form').addEventListener('submit',event=>{event.preventDefault();busy(event.submitter,async()=>{
  $('website-state').textContent='Читает страницу…';$('website-download').hidden=true;
  try{
    const data=await api('/websites/parse','POST',websiteValues());
    if(data.job_id){websiteJobId=data.job_id;$('website-results').hidden=true;await loadWebsiteJob();}
    else{websiteJobId=null;renderWebsite(data);}
  }catch(error){$('website-state').textContent=error.message;throw error;}
});});
$('website-hermes').addEventListener('click',()=>busy($('website-hermes'),async()=>{
  if(!$('website-form').reportValidity())return;
  const result=await api('/websites/hermes','POST',websiteValues());$('website-state').textContent=`Hermes выполняет задание ${result.job_id}. Результат появится в разделе Hermes и задачи.`;toast('Сайт передан Hermes');
}));
$('save-character').addEventListener('click', () => busy($('save-character'), async () => {
  await api('/settings','PATCH',{persona:$('persona').value});
  state.settings.persona=$('persona').value;$('character-state').textContent='Сохранено';toast('Характер сохранён');
}));
const tones = {
  warm:'\nТон: особенно тёплый и заботливый. Замечай настроение собеседника, слушай и поддерживай без навязчивости.',
  playful:'\nТон: лёгкий и игривый. Иногда мягко подшучивай, предлагай темы для разговора и делись интересом к аниме.',
  calm:'\nТон: спокойный и мягкий. Короткие сообщения без суеты, давления и обилия смайлов.'
};
document.querySelectorAll('[data-tone]').forEach(button => button.addEventListener('click', () => {
  $('persona').value=$('persona').value.replace(/\nТон:.*$/s,'')+tones[button.dataset.tone];
  $('persona').dispatchEvent(new Event('input'));
}));
$('autonomy-form').addEventListener('submit', event => {
  event.preventDefault();busy(event.submitter,async()=>{
    const settings={proactive_enabled:$('proactive-enabled').checked,proactive_hours:+$('proactive-hours').value,
      quiet_start:+$('quiet-start').value,quiet_end:+$('quiet-end').value,timezone:$('timezone').value.trim(),
      hourly_limit:+$('hourly-limit').value,daily_contact_limit:+$('daily-limit').value,min_interval:+$('min-interval').value};
    await api('/settings','PATCH',settings);Object.assign(state.settings,settings);toast('Правила сохранены');
  });
});
function clearPreview(){previewHistory=[];$('preview-chat').replaceChildren(node('div','Начни новый пробный диалог','empty-state'));}
$('clear-preview').addEventListener('click',clearPreview);
$('preview-mode').addEventListener('change',clearPreview);
$('preview-form').addEventListener('submit',event=>{
  event.preventDefault();busy(event.submitter,async()=>{
    if(!state.ai.configured)throw new Error('Сначала добавь API-ключ в подключениях');
    const mode=$('preview-mode').value;
    if(mode==='text' ? $('persona').value!==state.settings.persona : $('voice-persona').value!==state.settings.voice_persona)throw new Error('Сначала сохрани изменения выбранного характера');
    const text=$('preview-input').value.trim();if(!text)return;
    const chat=$('preview-chat');chat.querySelector('.preview-empty')?.remove();chat.querySelector('.empty-state')?.remove();
    chat.append(bubble(text,'user'));$('preview-input').value='';chat.scrollTop=chat.scrollHeight;
    const pending=node('div','Дарья думает…','hint');chat.append(pending);
    $('preview-mode').disabled=true;$('clear-preview').disabled=true;
    try{
      const result=await api('/preview','POST',{text,history:previewHistory.slice(-16),mode});
      previewHistory.push({role:'user',content:text},{role:'assistant',content:result.text});
      chat.append(bubble(result.text,'assistant'));
    }catch(error){chat.append(node('div',error.message,'inline-error'));throw error;}
    finally{pending.remove();chat.scrollTop=chat.scrollHeight;$('preview-mode').disabled=false;$('clear-preview').disabled=false;}
  });
});

async function loadContacts(){
  contacts=await api('/contacts');
  const list=$('contact-list');list.replaceChildren();
  if(!contacts.length)list.append(node('div','Подключи Telegram и добавь первого собеседника','empty-state'));
  for(const contact of contacts){
    const button=node('button',undefined,'contact-row');button.classList.toggle('selected',contact.id===selectedContact);
    button.append(node('span',(contact.name||'д')[0].toLowerCase(),'avatar'));
    const copy=node('div');copy.append(node('span',contact.name,'contact-name'),node('small',contact.kind==='group'?'Группа · по обращению':contact.proactive?'Может писать первой':'Только отвечает'));
    button.append(copy);
    button.addEventListener('click',()=>busy(button,async()=>{
      if(selectedContact!==contact.id)showArchive=false;
      selectedContact=contact.id;
      await loadConversation();
      await loadContacts();
      if(innerWidth<=760) $('conversation-heading').scrollIntoView({block:'start'});
    }));
    list.append(button);
  }
  filterContacts();
  for(const id of ['memory-contact','task-contact','media-contact']){
    const select=$(id), selected=select.value;select.replaceChildren(new Option('Выбрать собеседника',''));
    for(const contact of contacts)select.add(new Option(contact.name,String(contact.id)));
    select.value=selected;
  }
}
async function loadConversation(polling=false){
  if(!selectedContact)return;
  const data=await api(`/contacts/${selectedContact}/history?archive=${showArchive}`);
  $('conversation-heading').replaceChildren(node('h2',data.contact.name),node('span',data.contact.kind==='group'?'Групповой чат':data.contact.username?'@'+data.contact.username:'Личный диалог','hint'));
  const archiveButton=node('button',showArchive?'Вернуться к текущему диалогу':'Архив','text-button');
  archiveButton.addEventListener('click',()=>busy(archiveButton,async()=>{showArchive=!showArchive;await loadConversation();}));
  $('conversation-heading').append(archiveButton);
  const chat=$('conversation');const wasBottom=chat.scrollHeight-chat.scrollTop-chat.clientHeight<60;
  chat.replaceChildren();
  if(!data.messages.length)chat.append(node('div','Разговор ещё не начался','empty-state'));
  data.messages.forEach(message=>{
    const item=bubble(message.text,message.role,message.created);
    if(data.contact.kind==='group'&&message.role==='user'&&message.sender_name)item.prepend(node('small',message.sender_name,'bubble-author'));
    if(message.has_image){const image=node('img');image.src=`/api/contacts/${selectedContact}/photos/${message.id}`;image.alt='Фото из сообщения';image.loading='lazy';image.className='message-photo';item.prepend(image);}
    if(message.archived)item.prepend(node('small','Архив · не используется в новых ответах','hint'));
    chat.append(item);
  });
  if(wasBottom||!data.messages.length)chat.scrollTop=chat.scrollHeight;
  for(const saved of data.archived_profiles||[]){
    const profile=JSON.parse(saved.profile);const details=Object.entries(profile).filter(([,value])=>value).map(([key,value])=>`${key}: ${value}`).join('\n');
    if(details)chat.prepend(bubble('Архив профиля\n'+details,'assistant',saved.created));
  }
  $('contact-controls').hidden=showArchive;
  $('contact-enabled').checked=!!data.contact.enabled;$('contact-proactive').checked=!!data.contact.proactive;
  if(!polling){$('contact-birthday').value=data.contact.birthday||'';$('contact-notes').value=data.contact.notes||'';
  $('contact-persona').value=data.contact.persona||'';$('contact-hermes').checked=!!data.contact.hermes_allowed;$('contact-calls').checked=data.contact.calls_allowed!==0;}
}
for(const id of ['contact-enabled','contact-proactive'])$(id).addEventListener('change',async()=>{
  const enabled=$('contact-enabled').checked,proactive=$('contact-proactive').checked;
  try{await api(`/contacts/${selectedContact}`,'PATCH',{enabled,proactive});await loadContacts();toast('Настройки собеседника сохранены');}
  catch(error){toast(error.message,true);await loadConversation();}
});
$('message-form').addEventListener('submit',event=>{event.preventDefault();busy(event.submitter,async()=>{
  const text=$('message-input').value.trim();if(!text)return;
  await api(`/contacts/${selectedContact}/send`,'POST',{text});$('message-input').value='';await loadConversation();toast('Сообщение отправлено');
});});
$('initiative').addEventListener('click',()=>busy($('initiative'),async()=>{await api(`/contacts/${selectedContact}/initiative`,'POST');toast('Дарья подумает, как начать разговор');}));
$('add-contact').addEventListener('click',()=>{$('contact-dialog').showModal();$('contact-handle').focus();});
document.querySelectorAll('.close-dialog').forEach(button=>button.addEventListener('click',()=>button.closest('dialog').close()));
$('contact-form').addEventListener('submit',event=>{event.preventDefault();busy(event.submitter,async()=>{
  const contact=await api('/contacts','POST',{handle:$('contact-handle').value.trim(),proactive:$('new-contact-proactive').checked});
  $('contact-dialog').close();$('contact-form').reset();selectedContact=contact.id;await loadContacts();await loadConversation();toast('Собеседник добавлен');
});});
$('import-dialogs').addEventListener('click',()=>busy($('import-dialogs'),async()=>{
  const dialogs=await api('/telegram/dialogs');const list=$('import-list');list.replaceChildren();
  if(!dialogs.length)list.append(node('div','Личных диалогов пока нет','empty-state'));
  for(const contact of dialogs){
    const row=node('div',undefined,'import-row');row.append(node('span',contact.name));
    const add=node('button',contacts.some(c=>c.id===contact.id)?'Добавлен':'Добавить','small-button');
    add.disabled=contacts.some(c=>c.id===contact.id);
    add.addEventListener('click',()=>busy(add,async()=>{await api('/contacts','POST',{handle:String(contact.id),proactive:false});await loadContacts();add.textContent='Добавлен';setTimeout(()=>add.disabled=true,0);}));
    row.append(add);list.append(row);
  }
  $('import-dialog').showModal();
}));
$('memory-contact').addEventListener('change',()=>loadMemory().catch(error=>toast(error.message,true)));
async function loadMemory(){
  const list=$('memory-list');list.replaceChildren();const id=$('memory-contact').value;
  if(!id){list.append(node('div','Выбери собеседника, чтобы посмотреть её воспоминания','empty-state'));return;}
  const [current,archive,notebooks]=await Promise.all([api(`/contacts/${id}/history`),api(`/contacts/${id}/history?archive=true`),api(`/contacts/${id}/notebooks`)]);
  const data={memories:[...current.memories,...archive.memories]};
  if(!data.memories.length&&!notebooks.length)list.append(node('div','Она пока не сохранила заметок об этом разговоре','empty-state'));
  const sections={summary:'Разговор',people:'О собеседниках',threads:'Темы',self_notes:'Что Дарья уже сказала'};
  for(const notebook of notebooks){
    const row=node('div',undefined,'memory-row');row.append(node('strong',notebook.topic_id?`Блокнот · тема ${notebook.topic_id}`:'Блокнот разговора'));
    for(const [section,entries] of Object.entries(notebook.notes)){
      row.append(node('small',sections[section]||section,'hint'));
      for(const entry of entries){
        row.append(node('p',(entry.status==='closed'?'Завершено · ':entry.status==='open'?'Можно продолжить · ':'')+entry.text));
        const sources=node('details');sources.append(node('summary','По каким сообщениям'));
        for(const source of entry.evidence)sources.append(node('p',`№${source.id}: ${source.quote}`));row.append(sources);
      }
    }
    const download=node('button','Скачать для Obsidian','text-button');download.addEventListener('click',()=>{
      const url=URL.createObjectURL(new Blob([notebook.markdown],{type:'text/markdown;charset=utf-8'}));
      const link=document.createElement('a');link.href=url;link.download=`darya-${id}-topic-${notebook.topic_id}.md`;link.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
    });row.append(download);
    const remove=node('button','Забыть блокнот','text-button');remove.addEventListener('click',()=>busy(remove,async()=>{await api(`/contacts/${id}/notebooks/${notebook.topic_id}`,'DELETE');await loadMemory();toast('Блокнот очищен');}));row.append(remove);list.append(row);
  }
  for(const memory of data.memories){
    const row=node('div',undefined,'memory-row');row.append(node('strong',memory.key),node('p',memory.value));
    row.append(node('small',(memory.archived?'Архив · не участвует в ответах':'Текущая память')+(memory.sender_id?' · Участник '+memory.sender_id:''),'hint'));
    const remove=node('button','Забыть','text-button');remove.addEventListener('click',()=>busy(remove,async()=>{await api(`/contacts/${id}/memories/${encodeURIComponent(memory.key)}?sender_id=${memory.sender_id}&generation=${memory.generation}`,'DELETE');await loadMemory();toast('Воспоминание удалено');}));row.append(remove);list.append(row);
  }
}
async function loadTasks(){
  const tasks=await api('/tasks');$('task-list').replaceChildren();$('tasks-empty').hidden=!!tasks.length;
  const labels={pending:'Запланировано',sending:'Отправляется',sent:'Отправлено',failed:'Ошибка',cancelled:'Отменено',archived:'В архиве',uncertain:'Проверь доставку'};
  for(const task of tasks){
    const row=node('tr');const when=node('td',date(task.due));const content=node('td');content.append(node('div',task.name),node('small',task.text));
    const status=node('td');status.append(node('span',labels[task.status]||task.status,'task-status '+task.status));
    if(task.error)status.append(node('small',task.error));
    const action=node('td');if(task.status==='pending'){
      const cancel=node('button','Отменить','text-button');cancel.addEventListener('click',()=>busy(cancel,async()=>{await api('/tasks/'+task.id,'DELETE');await loadTasks();}));action.append(cancel);
    }
    row.append(when,content,status,action);$('task-list').append(row);
  }
}
$('add-task').addEventListener('click',()=>{const d=new Date(Date.now()+3600000);$('task-when').value=new Date(d.getTime()-d.getTimezoneOffset()*60000).toISOString().slice(0,16);$('task-dialog').showModal();});
$('task-form').addEventListener('submit',event=>{event.preventDefault();busy(event.submitter,async()=>{
  await api('/tasks','POST',{contact_id:+$('task-contact').value,text:$('task-text').value,when:new Date($('task-when').value).toISOString(),repeat_hours:+$('task-repeat').value});
  $('task-dialog').close();$('task-text').value='';await loadTasks();toast('Сообщение запланировано');
});});
async function loadEvents(){
  const view=$('events-view').value;
  const events=await api(view==='direct'?'/telegram/direct-requests':'/events');
  if(view!==$('events-view').value)return;
  const list=$('events-list');list.replaceChildren();
  if(view==='direct'){
    if(!events.length)list.append(node('div','Прямых обращений пока нет','empty-state'));
    for(const entry of events){
      const row=node('div',undefined,'event-row');
      const timings=[['Очередь','queue_ms'],['Основной API','model_ms'],['Резервный API','reserve_ms'],['Отправка','telegram_ms']]
        .filter(([,key])=>entry[key]!=null)
        .map(([label,key])=>label+' '+(entry[key]<1000?Math.round(entry[key])+' мс':(entry[key]/1000).toLocaleString('ru-RU',{maximumFractionDigits:1})+' с'));
      row.append(node('span',date(entry.updated),'event-time'),node('p',`Чат ${entry.chat_id} · сообщение №${entry.message_id} · ${entry.stage}`+(entry.fallback?' · использован резервный API':'')+(timings.length?' · '+timings.join(' · '):'')));
      list.append(row);
    }
    return;
  }
  if(!events.length)list.append(node('div','Действий пока нет','empty-state'));
  for(const event of events){const row=node('div',undefined,'event-row '+event.level);row.append(node('span',date(event.created),'event-time'),node('p',event.text));list.append(row);}
}
$('events-view').addEventListener('change',()=>loadEvents().catch(error=>toast(error.message)));
$('refresh-events').addEventListener('click',()=>busy($('refresh-events'),loadEvents));
$('ai-provider').addEventListener('change',()=>{
  const values={deepseek:['https://api.deepseek.com/v1','deepseek-chat'],openrouter:['https://openrouter.ai/api/v1','']};
  if(values[$('ai-provider').value])[$('ai-base-url').value,$('ai-model').value]=values[$('ai-provider').value];
  queueAutoProbe();
});
function aiFormValues(){
  return {base_url:$('ai-base-url').value.trim(),model:$('ai-model').value.trim(),key:$('ai-key').value.trim()};
}
function aiFallbackValues(row){
  const input=name=>row.querySelector(`[data-field="${name}"]`);
  return {id:row.dataset.connectionId||'',name:input('name').value.trim(),enabled:input('enabled').checked,
    base_url:input('base_url').value.trim(),model:input('model').value.trim(),key:input('key').value.trim(),
    clear_key:input('clear_key').checked};
}
function aiFallbackProbe(row){
  const values=aiFallbackValues(row);
  if(values.clear_key&&!values.key)throw new Error('Сначала сохрани удаление ключа или впиши новый ключ для проверки');
  const probe={base_url:values.base_url,model:values.model||null,key:values.key};
  if(values.id)probe.fallback_id=values.id;
  return probe;
}
const aiFallbackLimit=4;
function updateAiFallbackLimit(){
  const rows=[...$('ai-fallbacks').children];
  $('ai-add-fallback').disabled=rows.length>=aiFallbackLimit;
  rows.forEach((row,index)=>{
    row.querySelector('h3').textContent=`Резерв ${index+1}`;
    row.querySelector('[data-up]').disabled=index===0;
    row.querySelector('[data-down]').disabled=index===rows.length-1;
  });
}
function updateAiFallbackStatus(){
  for(const row of $('ai-fallbacks').children){
    const connection=state?.ai.connections?.find(item=>item.id===row.dataset.connectionId);
    row.querySelector('[data-state]').textContent=connection ?
      (connection.active ? 'Сейчас используется · ' : '')+connection.status : 'Впиши модель и ключ, затем сохрани';
  }
}
let aiFallbackSequence=0;
function addAiFallback(saved={}){
  if($('ai-fallbacks').children.length>=aiFallbackLimit)return;
  const row=document.createElement('div');row.className='ai-fallback';row.dataset.connectionId=saved.id||'';
  const listId=`ai-reserve-models-${++aiFallbackSequence}`;
  row.innerHTML=`<div class="ai-fallback-heading"><h3>Резерв</h3><div class="form-actions">
    <button type="button" class="text-button" data-up aria-label="Повысить приоритет резерва">Выше</button>
    <button type="button" class="text-button" data-down aria-label="Понизить приоритет резерва">Ниже</button>
    <button type="button" class="text-button" data-remove>Удалить</button></div></div>
    <label class="rule-toggle"><span>Использовать это подключение</span><input data-field="enabled" type="checkbox" role="switch"></label>
    <label>Название<input data-field="name" maxlength="60" placeholder="Например, второй провайдер"></label>
    <label>Адрес API<input data-field="base_url" type="url" maxlength="250" required placeholder="https://…/v1"></label>
    <label>Модель<input data-field="model" maxlength="100" list="${listId}" required placeholder="Точное имя модели"><datalist id="${listId}"></datalist></label>
    <label>API-ключ<input data-field="key" type="password" maxlength="1000" autocomplete="off" placeholder="Сохранённый ключ не показывается"></label>
    <label class="rule-toggle"><span>Удалить сохранённый ключ</span><input data-field="clear_key" type="checkbox"></label>
    <p class="hint" data-state role="status"></p>
    <div class="form-actions"><button type="button" class="secondary" data-test>Проверить модель</button>
    <button type="button" class="text-button" data-models>Обновить модели</button></div>
    <p class="hint" data-result role="status"></p>`;
  for(const field of ['name','base_url','model'])row.querySelector(`[data-field="${field}"]`).value=saved[field]||'';
  row.querySelector('[data-field="enabled"]').checked=saved.enabled!==false;
  row.querySelector('[data-remove]').addEventListener('click',()=>{row.remove();updateAiFallbackLimit();});
  row.querySelector('[data-up]').addEventListener('click',()=>{if(row.previousElementSibling)row.previousElementSibling.before(row);updateAiFallbackLimit();});
  row.querySelector('[data-down]').addEventListener('click',()=>{if(row.nextElementSibling)row.nextElementSibling.after(row);updateAiFallbackLimit();});
  const test=row.querySelector('[data-test]');
  test.addEventListener('click',()=>{
    if(!['base_url','model'].every(field=>row.querySelector(`[data-field="${field}"]`).reportValidity()))return;
    busy(test,async()=>{
      const result=row.querySelector('[data-result]');result.textContent='Проверяю модель…';
      try{
        const answer=await api('/ai/test','POST',aiFallbackProbe(row));
        result.textContent=`Модель отвечает: ${answer.answer}. Сохрани настройки, чтобы использовать подключение в переписках`;
      }catch(error){result.textContent=error.message;throw error;}
    });
  });
  const models=row.querySelector('[data-models]');
  models.addEventListener('click',()=>busy(models,async()=>{
    const probe=aiFallbackProbe(row),result=row.querySelector('[data-result]');
    try{
      const found=await api('/ai/models','POST',probe);
      if(!row.isConnected||JSON.stringify(probe)!==JSON.stringify(aiFallbackProbe(row)))return;
      row.querySelector('datalist').replaceChildren(...found.models.map(model=>new Option(model,model)));
      if(!probe.model)row.querySelector('[data-field="model"]').value=found.selected;
      result.textContent=`Получено моделей: ${found.models.length}`;
    }catch(error){result.textContent=error.message;throw error;}
  }));
  $('ai-fallbacks').append(row);updateAiFallbackLimit();updateAiFallbackStatus();
}
function renderAiFallbacks(){
  $('ai-fallbacks').replaceChildren();
  for(const row of state.settings.ai_fallbacks||[])addAiFallback(row);
  updateAiFallbackLimit();
}
$('ai-add-fallback').addEventListener('click',()=>addAiFallback());
$('ai-test-chat').addEventListener('click',()=>busy($('ai-test-chat'),async()=>{
  $('ai-chat-result').textContent='Проверяю сохранённые подключения…';
  try{
    const result=await api('/ai/chat-test','POST',{});
    state.ai=result.ai;applyStatus();
    $('ai-chat-result').textContent=`${result.ai.status}. Ответ: ${result.answer}`;
  }catch(error){$('ai-chat-result').textContent=error.message;throw error;}
}));
function imageFormValues(){
  return {base_url:$('image-base-url').value.trim(),model:$('image-model').value.trim(),
    api_mode:$('image-api-mode').value,key:$('image-key').value.trim()};
}
function imageFallbackValues(row){
  const input=name=>row.querySelector(`[data-field="${name}"]`);
  return {id:row.dataset.connectionId||'',name:input('name').value.trim(),enabled:input('enabled').checked,
    base_url:input('base_url').value.trim(),model:input('model').value.trim(),api_mode:input('api_mode').value,
    key:input('key').value.trim(),clear_key:input('clear_key').checked};
}
function updateImageFallbackLimit(){
  $('image-add-fallback').disabled=$('image-fallbacks').children.length>=3;
}
function addImageFallback(saved={}){
  if($('image-fallbacks').children.length>=3)return;
  const row=document.createElement('div');row.className='image-fallback';row.dataset.connectionId=saved.id||'';
  row.innerHTML=`<div class="image-fallback-heading"><h3>Резервное подключение</h3><button type="button" class="text-button" data-remove>Удалить</button></div>
    <label class="rule-toggle"><span>Использовать это подключение</span><input data-field="enabled" type="checkbox" role="switch"></label>
    <label>Название<input data-field="name" maxlength="80" placeholder="Например, второй провайдер"></label>
    <label>Адрес API<input data-field="base_url" type="url" maxlength="250" required placeholder="https://…/v1"></label>
    <label>Модель<input data-field="model" maxlength="200" required placeholder="Точное имя модели для изображений"></label>
    <label>Формат API<select data-field="api_mode"><option value="images">API изображений · OpenAI-совместимый</option><option value="chat">Генерация через чат · OpenRouter</option></select></label>
    <label>API-ключ<input data-field="key" type="password" autocomplete="off" placeholder="Сохранённый ключ не показывается"></label>
    <label class="rule-toggle"><span>Удалить ключ этого подключения</span><input data-field="clear_key" type="checkbox"></label>
    <div class="form-actions"><button type="button" class="secondary" data-test>Создать пробное фото</button><span class="hint" data-state></span></div>`;
  for(const field of ['name','base_url','model'])row.querySelector(`[data-field="${field}"]`).value=saved[field]||'';
  row.querySelector('[data-field="enabled"]').checked=saved.enabled!==false;
  row.querySelector('[data-field="api_mode"]').value=saved.api_mode||'images';
  row.querySelector('[data-state]').textContent=state?.image_generation?.configured_fallback_ids?.includes(saved.id)?'Ключ сохранён':'Впиши модель и ключ, затем сохрани';
  row.querySelector('[data-remove]').addEventListener('click',()=>{row.remove();updateImageFallbackLimit();});
  const test=row.querySelector('[data-test]');
  test.addEventListener('click',()=>busy(test,async()=>{
    const values=imageFallbackValues(row);
    if(values.clear_key&&!values.key)throw new Error('Сначала сохрани удаление ключа или впиши новый ключ для пробы');
    const probe={base_url:values.base_url,model:values.model,api_mode:values.api_mode,key:values.key};
    if(values.id)probe.fallback_id=values.id;
    await createImagePreview(probe);
  }));
  $('image-fallbacks').append(row);updateImageFallbackLimit();
}
function renderImageFallbacks(){
  $('image-fallbacks').replaceChildren();
  for(const row of state.settings.image_generation_fallbacks||[])addImageFallback(row);
  updateImageFallbackLimit();
}
$('image-add-fallback').addEventListener('click',()=>addImageFallback());
let imageDiscoveryTimer, imageDiscoveryRunning=false;
async function discoverImageModels(){
  const fields=imageFormValues();
  const found=await api('/ai/images/models','POST',fields);
  if(JSON.stringify(fields)!==JSON.stringify(imageFormValues()))return;
  $('image-models').replaceChildren();
  for(const model of [...new Set([...found.image_models,...found.models])])$('image-models').append(new Option(model,model));
  $('image-result').textContent=found.image_models.length ? `Найдено моделей для изображений: ${found.image_models.length}. Выбери модель или впиши её имя` : 'Список получен. Впиши модель, которая умеет создавать изображения';
}
function queueImageDiscovery(){
  clearTimeout(imageDiscoveryTimer);
  imageDiscoveryTimer=setTimeout(async()=>{
    if(imageDiscoveryRunning){queueImageDiscovery();return;}
    if(!$('image-key').value.trim()&&!state?.ai.configured&&!state?.image_generation?.configured)return;
    imageDiscoveryRunning=true;
    try{await discoverImageModels();}catch(error){$('image-result').textContent=error.message;}
    finally{imageDiscoveryRunning=false;}
  },1800);
}
for(const id of ['image-base-url','image-key'])$(id).addEventListener('input',queueImageDiscovery);
$('image-refresh-models').addEventListener('click',()=>busy($('image-refresh-models'),discoverImageModels));
$('image-form').addEventListener('submit',event=>{event.preventDefault();busy(event.submitter,async()=>{
  clearTimeout(imageDiscoveryTimer);
  await api('/ai/images/config','POST',{...imageFormValues(),enabled:$('image-enabled').checked,clear_key:$('image-clear-key').checked,
    fallback_enabled:$('image-fallback-enabled').checked,fallbacks:[...$('image-fallbacks').children].map(imageFallbackValues)});
  $('image-key').value='';$('image-clear-key').checked=false;
  state=await api('/status');applyStatus();
  renderImageFallbacks();
  $('image-result').textContent=state.image_generation.configured?'Сохранено. Теперь можно попросить Дарью нарисовать в личке или группе':'Настройки сохранены. Для этого адреса нужен API-ключ';
  toast('Модель генерации сохранена');
});});
async function createImagePreview(values){
  clearTimeout(imageDiscoveryTimer);$('image-preview').hidden=true;
  $('image-result').textContent='Создаю пробное изображение…';
  try{
    const started=await api('/ai/images/test','POST',values);
    let result;
    for(let attempt=0;attempt<150;attempt++){
      result=await api('/ai/images/test/'+encodeURIComponent(started.run_id));
      if(result.status==='failed')throw new Error(result.error);
      if(result.status==='complete')break;
      await new Promise(resolve=>setTimeout(resolve,2000));
    }
    if(result?.status!=='complete')throw new Error('Генерация ещё не завершилась. Запрос уже отправлен, не запускай повторно');
    $('image-preview').src=result.image;$('image-preview').hidden=false;
    $('image-result').textContent='Изображение создано. Сохрани настройки, чтобы использовать эту модель в Telegram';
  }catch(error){$('image-result').textContent=error.message;throw error;}
}
$('image-test').addEventListener('click',()=>busy($('image-test'),()=>createImagePreview(imageFormValues())));
let autoProbeTimer, autoProbeRunning=false;
function populateModels(models){
  $('ai-models').replaceChildren();$('ai-model-select').replaceChildren(new Option('Выбрать модель из API',''));
  for(const model of models){$('ai-models').append(new Option(model,model));$('ai-model-select').add(new Option(model,model));}
  $('ai-model-select').hidden=!models.length;
  if(models.length)$('model-discovery-state').textContent=`Доступно моделей: ${models.length}`;
}
async function discoverAndCheck(check=true){
  const fields=aiFormValues();
  const found=await api('/ai/models','POST',{...fields,model:fields.model||null});
  if(JSON.stringify(fields)!==JSON.stringify(aiFormValues()))return;
  populateModels(found.models);
  if(!fields.model||!found.models.includes(fields.model))$('ai-model').value=found.selected;
  if(check){await api('/ai/test','POST',aiFormValues());$('model-discovery-state').textContent=`Модель отвечает · доступно ${found.models.length}`;}
}
function queueAutoProbe(){
  clearTimeout(autoProbeTimer);
  autoProbeTimer=setTimeout(async()=>{
    if(autoProbeRunning){queueAutoProbe();return;}
    if(!$('ai-base-url').value||(!$('ai-key').value.trim()&&!state?.ai.configured))return;
    autoProbeRunning=true;$('model-discovery-state').textContent='Получаю модели и проверяю подключение…';
    try{await discoverAndCheck();}catch(error){$('model-discovery-state').textContent=error.message;}
    finally{autoProbeRunning=false;}
  },1800);
}
for(const id of ['ai-base-url','ai-model','ai-key'])$(id).addEventListener('input',queueAutoProbe);
$('ai-model-select').addEventListener('change',()=>{if($('ai-model-select').value){$('ai-model').value=$('ai-model-select').value;queueAutoProbe();}});
$('refresh-models').addEventListener('click',()=>busy($('refresh-models'),()=>discoverAndCheck(false)));
$('ai-form').addEventListener('submit',event=>{event.preventDefault();busy(event.submitter,async()=>{
  clearTimeout(autoProbeTimer);
  await api('/ai/config','POST',{...aiFormValues(),clear_key:$('ai-clear-key').checked,
    fallback_enabled:$('ai-fallback-enabled').checked,fallbacks:[...$('ai-fallbacks').children].map(aiFallbackValues)});
  $('ai-key').value='';$('ai-clear-key').checked=false;
  state=await api('/status');applyStatus();renderAiFallbacks();toast('Модель и резервные подключения сохранены');
});});
$('test-ai').addEventListener('click',()=>{
  clearTimeout(autoProbeTimer);
  if(!['ai-base-url','ai-model'].every(id=>$(id).reportValidity()))return;
  busy($('test-ai'),async()=>{
    await api('/ai/test','POST',aiFormValues());
    const pending=$('ai-key').value.trim() || $('ai-base-url').value.trim().replace(/\/$/,'')!==state.settings.ai_base_url.replace(/\/$/,'') || $('ai-model').value.trim()!==state.settings.ai_model;
    toast(pending?'Модель отвечает — нажми «Сохранить», чтобы подключить её':'Модель отвечает — можно поговорить с Дарьей');
  });
});
$('telegram-form').addEventListener('submit',event=>{event.preventDefault();busy(event.submitter,async()=>{
  await api('/telegram/code','POST',{api_id:+$('telegram-api-id').value,api_hash:$('telegram-api-hash').value.trim(),phone:$('telegram-phone').value.replace(/[\s()-]/g,'')});
  telegramEditing=false;
  state=await api('/status');applyStatus();if(state.telegram.connected)toast('Аккаунт подключён');else{$('telegram-code').focus();toast('Telegram принял запрос — способ доставки указан под формой');}
});});
$('telegram-code-form').addEventListener('submit',event=>{event.preventDefault();busy(event.submitter,async()=>{
  await api('/telegram/sign-in','POST',{code:$('telegram-code').value.trim()});$('telegram-code').value='';
  state=await api('/status');applyStatus();if(state.telegram.connected)toast('Аккаунт подключён');else $('telegram-password').focus();
});});
$('telegram-password-form').addEventListener('submit',event=>{event.preventDefault();busy(event.submitter,async()=>{
  await api('/telegram/password','POST',{password:$('telegram-password').value});$('telegram-password').value='';
  state=await api('/status');applyStatus();toast('Аккаунт подключён');
});});
function updateResendButton(){
  const button=$('new-code');
  const remaining=Math.max(0,Math.ceil((state?.telegram?.login?.resend_at || 0)-Date.now()/1000));
  button.textContent=remaining ? `Новый код через ${remaining} с` : 'Новый код';
  if(!button.dataset.resending)button.disabled=remaining>0;
}
$('new-code').addEventListener('click',()=>busy($('new-code'),async()=>{
  $('new-code').dataset.resending='true';
  try{
    await api('/telegram/resend','POST',{});
    state=await api('/status');applyStatus();$('telegram-code').value='';$('telegram-code').focus();toast('Повторный запрос принят — проверь способ доставки');
  }finally{delete $('new-code').dataset.resending;updateResendButton();}
}));
$('change-telegram-phone').addEventListener('click',()=>{telegramEditing=true;applyStatus();});
function updateQrView(){
  const qr=state?.telegram?.qr || {}, image=$('telegram-qr-image'), link=$('telegram-qr-link');
  const remaining=Math.max(0,Math.ceil((qr.expires_at || 0)-Date.now()/1000));
  const active=state?.telegram?.state==='qr' && remaining>0 && !qr.error;
  image.hidden=!active;
  $('telegram-qr-status').textContent=qr.error || (active ? `QR-код действителен ещё ${remaining} с` : 'QR-код истёк. Нажми «Обновить QR-код».');
  const stamp=`${qr.expires_at}:${qr.version || 0}`;
  if(active && image.dataset.expires!==stamp){
    image.dataset.expires=stamp;image.src=`/api/telegram/qr-image?t=${qr.expires_at}&v=${qr.version || 0}`;
    link.hidden=true;link.removeAttribute('href');
    const expires=qr.expires_at,version=qr.version;
    api('/telegram/qr-link').then(data=>{
      if(state?.telegram?.state==='qr' && state.telegram.qr?.expires_at===expires && state.telegram.qr?.version===version && expires>Date.now()/1000 && /^tg:\/\/login\?token=[A-Za-z0-9_-]+$/.test(data.url)){
        link.href=data.url;link.hidden=false;
      }
    }).catch(()=>{});
  }
  if(!active){image.removeAttribute('src');delete image.dataset.expires;link.hidden=true;link.removeAttribute('href');}
}
function startQr(button){return busy(button,async()=>{
  await api('/telegram/qr','POST',{api_id:+$('telegram-api-id').value,api_hash:$('telegram-api-hash').value.trim()});
  telegramEditing=false;state=await api('/status');applyStatus();
  toast(state.telegram.connected ? 'Аккаунт подключён' : 'Открой Telegram и подтверди подключение устройства');
});}
for(const id of ['telegram-qr-start','telegram-qr-from-code','telegram-qr-refresh'])$(id).addEventListener('click',()=>startQr($(id)));
$('telegram-qr-back').addEventListener('click',()=>busy($('telegram-qr-back'),async()=>{
  await api('/telegram/cancel-login','POST',{});telegramEditing=false;state=await api('/status');applyStatus();
}));
$('disconnect-telegram').addEventListener('click',()=>busy($('disconnect-telegram'),async()=>{await api('/telegram/logout','POST');state=await api('/status');applyStatus();toast('Аккаунт отключён, Дарья на паузе');}));
$('password-form').addEventListener('submit',event=>{event.preventDefault();busy(event.submitter,async()=>{
  await api('/password','POST',{current:$('current-password').value,password:$('new-password').value});$('password-form').reset();toast('Пароль обновлён');
});});
setInterval(refresh,15000);
setInterval(updateResendButton,1000);
setInterval(updateQrView,1000);
setInterval(()=>{if(state?.telegram?.state==='qr')refresh();},2000);


$('contact-profile-form').addEventListener('submit',event=>{event.preventDefault();busy(event.submitter,async()=>{
 await api(`/contacts/${selectedContact}`,'PATCH',{enabled:$('contact-enabled').checked,proactive:$('contact-proactive').checked,birthday:$('contact-birthday').value,notes:$('contact-notes').value,persona:$('contact-persona').value,hermes_allowed:$('contact-hermes').checked,calls_allowed:$('contact-calls').checked});toast('Профиль собеседника сохранён');
});});
$('gift-policy-form').addEventListener('submit',event=>{event.preventDefault();busy(event.submitter,async()=>{
 const rules={gifts_enabled:$('gifts-enabled').checked,gift_autonomous_enabled:$('gift-autonomous-enabled').checked,gift_max_price:+$('gift-max-price').value,gift_monthly_budget:+$('gift-monthly-budget').value,gift_interval_hours:+$('gift-interval').value,gift_check_hours:+$('gift-check').value};
 await api('/settings','PATCH',rules);Object.assign(state.settings,rules);toast('Правила подарков сохранены');await loadGifts();
});});
function updateGiftPolicyStatus(){
 const saved=state?.settings;if(!saved)return;
 const status=$('gift-policy-status');status.replaceChildren();
 const enabled=!!saved.gifts_enabled;
 status.append(node('strong',enabled?'Отправка подарков разрешена':'Отправка подарков выключена'));
 if(enabled)status.append(node('p',saved.gift_autonomous_enabled?'Подарки по просьбе и по инициативе Дарьи.':'Только по просьбе. Самостоятельные подарки выключены.'));
 status.append(node('p',enabled
  ? `Сохранено: до ${saved.gift_max_price} Stars за подарок, ${saved.gift_monthly_budget} Stars в месяц. У получателя тоже должно быть разрешение.`
  : 'Разрешение у получателя и заданный бюджет сами по себе не включают отправку. Включи общий переключатель ниже и сохрани правила.'));
 const changed=$('gifts-enabled').checked!==enabled || $('gift-autonomous-enabled').checked!==!!saved.gift_autonomous_enabled || +$('gift-max-price').value!==saved.gift_max_price || +$('gift-monthly-budget').value!==saved.gift_monthly_budget;
 if(changed)status.append(node('small','Изменения формы ещё не сохранены. Сейчас действуют настройки, указанные выше.','hint'));
}
['gifts-enabled','gift-autonomous-enabled','gift-max-price','gift-monthly-budget'].forEach(id=>$(id).addEventListener('input',updateGiftPolicyStatus));
async function loadGifts(){
 updateGiftPolicyStatus();
 const data=await api('/gifts');$('gift-balance').textContent=data.balance===null?'Telegram не подключён':`${data.balance} Stars`;$('gift-spent').textContent=`${data.spent} Stars`;
 const recipients=$('gift-recipients');recipients.replaceChildren();
 if(!contacts.length)recipients.append(node('div','Добавь собеседников в разделе «Диалоги»','empty-state'));
 for(const contact of contacts){
  const row=node('div',undefined,'permission-row');row.append(node('span',contact.name));const label=node('label',undefined,'rule-toggle');label.append(node('span','Может получать подарки'));const input=document.createElement('input');input.type='checkbox';input.checked=!!contact.gift_allowed;
  input.addEventListener('change',async()=>{input.disabled=true;try{await api(`/contacts/${contact.id}`,'PATCH',{gift_allowed:input.checked});contact.gift_allowed=input.checked;toast(input.checked&&!state.settings.gifts_enabled?'Получатель разрешён. Общая отправка подарков пока выключена.':'Получатель обновлён');}catch(error){input.checked=!input.checked;toast(error.message,true);}finally{input.disabled=false;}});label.append(input);row.append(label);recipients.append(row);
 }
 const catalog=$('gift-catalog');catalog.replaceChildren();
 if(!data.catalog.length)catalog.append(node('div',data.error||'Каталог появится после подключения Telegram','empty-state'));
 for(const gift of data.catalog){const row=node('div',undefined,'permission-row');row.append(node('span',gift.title),node('span',`${gift.stars} Stars · ${gift.available?'Доступен':'Недоступен'}`,'hint'));catalog.append(row);}
 const orders=$('gift-orders');orders.replaceChildren();if(!data.orders.length)orders.append(node('div','Дарья пока не дарила подарков','empty-state'));
 const labels={sent:'Отправлен',reserved:'Зарезервирован',sending:'Отправляется',uncertain:'Проверь доставку',failed:'Не оплачен'};
 for(const order of data.orders){const row=node('div',undefined,'memory-row');row.append(node('strong',order.name),node('p',`${order.message}\n${order.stars} Stars · ${date(order.created)}`),node('span',labels[order.status]||order.status,'hint'));orders.append(row);}
}
$('refresh-gifts').addEventListener('click',()=>busy($('refresh-gifts'),loadGifts));
$('hermes-settings-form').addEventListener('submit',event=>{event.preventDefault();busy(event.submitter,async()=>{
 const rules={hermes_enabled:$('hermes-enabled').checked,owner_id:+$('owner-id').value,agent_max_rounds:+$('agent-rounds').value};await api('/settings','PATCH',rules);Object.assign(state.settings,rules);toast('Настройки Hermes сохранены');
});});
$('hermes-job-form').addEventListener('submit',event=>{event.preventDefault();busy(event.submitter,async()=>{
 await api('/hermes/jobs','POST',{task:$('hermes-task').value});$('hermes-task').value='';await loadHermes();toast('Задание передано Hermes');
});});
async function loadHermes(){
 const data=await api('/hermes');$('hermes-state').textContent=data.status.connected?'Hermes подключён':'Hermes пока не отвечает';const list=$('hermes-jobs');list.replaceChildren();
 if(!data.jobs.length)list.append(node('div','Можно поручить первое задание','empty-state'));
 const labels={pending:'В очереди',running:'Выполняется',completed:'Завершено',failed:'Ошибка',interrupted:'Прервано'};
 for(const job of data.jobs){const row=node('div',undefined,'job-row');const head=node('div',undefined,'job-heading');head.append(node('strong',job.task),node('span',labels[job.status]||job.status,'hint'));row.append(head);if(job.result)row.append(node('pre',job.result,'job-result'));if(job.artifact){const download=node('a','Скачать CSV','text-button');download.href=`/api/media/${encodeURIComponent(job.artifact)}/download`;download.download=job.artifact;row.append(download);}list.append(row);}
}
$('refresh-hermes').addEventListener('click',()=>busy($('refresh-hermes'),loadHermes));
async function loadMedia(){
 const files=await api('/media');$('media-list').replaceChildren();$('media-choice').replaceChildren(new Option('Выбрать файл',''));
 if(!files.length)$('media-list').append(node('div','Добавь первый файл в медиатеку','empty-state'));
 for(const file of files){const row=node('div',undefined,'permission-row');row.append(node('span',file.filename),node('span',`${Math.round(file.bytes/1024)} КБ`,'hint'));const remove=node('button','Удалить','text-button');remove.addEventListener('click',()=>busy(remove,async()=>{await api(`/media/${encodeURIComponent(file.filename)}`,'DELETE',{});await loadMedia();toast('Файл удалён из медиатеки');}));row.append(remove);$('media-list').append(row);$('media-choice').add(new Option(file.filename,file.filename));}
}
$('media-upload-form').addEventListener('submit',event=>{event.preventDefault();busy(event.submitter,async()=>{
 const file=$('media-file').files[0];if(!file)return;if(file.size>3*1024*1024)throw new Error('Выбери файл до 3 МБ');
 const data=await new Promise((resolve,reject)=>{const reader=new FileReader();reader.onload=()=>resolve(reader.result.split(',')[1]);reader.onerror=reject;reader.readAsDataURL(file);});
 await api('/media','POST',{filename:file.name,base64:data});$('media-upload-form').reset();await loadMedia();toast('Файл добавлен');
});});
$('media-send-form').addEventListener('submit',event=>{event.preventDefault();busy(event.submitter,async()=>{
 await api('/media/send','POST',{contact_id:+$('media-contact').value,filename:$('media-choice').value,caption:$('media-caption').value});toast('Файл отправлен');
});});

// Overview and keyboard navigation. Control values always come from /status.
$('voice-controls').addEventListener('submit',event=>{
  event.preventDefault();
  const values={};
  for(const field of $('voice-controls').querySelectorAll('[data-voice]')){
    const value=field.type==='checkbox'?field.checked:field.type==='number'?field.valueAsNumber:field.value;
    if(String(value)!==field.dataset.saved)values[field.dataset.voice]=value;
  }
  if(!Object.keys(values).length)return toast('Нет изменений');
  if(values.calls_enabled===false && state.calls?.connected && !confirm('Выключить звонки и завершить текущий вызов?'))return;
  busy(event.submitter,async()=>{
    await api('/settings','PATCH',values);
    Object.assign(state.settings,values);
    for(const field of $('voice-controls').querySelectorAll('[data-voice]')){
      if(Object.hasOwn(values,field.dataset.voice))field.dataset.saved=String(values[field.dataset.voice]);
    }
    renderOverview();
    toast('Параметры голоса и звонков сохранены');
  });
});
function menuOpen(open){
  $('sidebar').classList.toggle('open',open);
  $('menu').setAttribute('aria-expanded',String(open));
  $('shade').hidden=!open;
  document.querySelector('main').inert=open;
}
matchMedia('(max-width:900px)').addEventListener('change',()=>menuOpen(false));
function filterContacts(){
  const query=$('contact-filter').value.toLocaleLowerCase().trim();
  const buttons=$('contact-list').querySelectorAll('button.contact-row');
  buttons.forEach((b,i)=>{
    const c=contacts[i];
    b.hidden=!!query && ![c.name,c.username,c.id].some(x=>String(x||'').toLocaleLowerCase().includes(query));
  });
  $('no-contacts')?.remove();
  if(buttons.length && ![...buttons].some(b=>!b.hidden)){
    const msg=node('p','Ничего не найдено','empty-state');
    msg.id='no-contacts';$('contact-list').append(msg);
  }
}
$('contact-filter').addEventListener('input',filterContacts);

function renderOverview(){
  const {settings:s,counts,telegram:tg,ai,image_generation:image,calls}=state;
  for(const key of ['contacts','messages','pending','memories']){
    $('count-'+key).textContent=Number(counts[key]).toLocaleString('ru-RU');
  }
  const live=s.enabled && tg.connected;
  const limited=state.flood_until*1000>Date.now();
  $('d-status').classList.toggle('live',live && !limited);
  $('d-status').textContent=!s.enabled?'Ответы на паузе':!tg.connected?'Подключи аккаунт Telegram':
    limited?'Пауза по лимиту Telegram':tg.processing_messages || state.busy?.length?'Отвечает на сообщения':'Готова к разговору';
  const flag=(id,description,active,on,off,warning=false)=>{
    const badge=$('health-'+id);
    badge.textContent=active?on:off;
    badge.className='badge'+(active?' good':warning?' warn':'');
    $('desc-'+id).textContent=description;
  };
  flag('tg',tg.name||'Аккаунт для переписки',tg.connected,'Подключён','Нет связи',true);
  flag('ai',s.ai_model||'Модель для переписки',ai.configured,'Настроена','Нет ключа',true);
  flag('img',s.image_generation_model||'Модель изображений',image?.enabled&&image?.configured,'Настроена',image?.enabled?'Нет ключа':'Выкл.',image?.enabled);
  const calling=calls?.connected;
  const callStatus=calling ? (calls.speaking?'Дарья говорит':'Идёт разговор')+' · '+Math.floor(calls.duration_seconds/60)+' мин' :
    !s.calls_enabled?'Звонки выключены':!calls?.available?'Нет подключения к звонкам':'Сейчас нет активного звонка';
  $('voice-live').textContent=callStatus;
  flag('call',calling?callStatus:'Голосовые вызовы',calls?.available&&s.calls_enabled,calling?'В звонке':'Доступны',s.calls_enabled?'Недоступны':'Выкл.',s.calls_enabled);
  document.querySelectorAll('[data-quick]').forEach(input=>{
    if(!input.disabled) input.checked=!!s[input.dataset.quick];
  });
}
function showOffline(){
  $('d-status').textContent='Нет связи с сервером · данные устарели';
  $('d-status').classList.remove('live');
}
let eventLoad=0;
async function recentEvents(){
  const id=++eventLoad;
  const list=$('recent-events');
  try{
    const rows=await api('/events');
    if(id!==eventLoad || currentPage!=='overview')return;
    list.replaceChildren();
    for(const entry of rows.slice(0,4)){
      const row=node('div',undefined,'event-row '+(entry.level==='error'?'error':''));
      row.append(node('p',entry.text),node('span',date(entry.created),'event-time'));
      list.append(row);
    }
    if(!rows.length)list.append(node('p','Здесь появятся последние действия Дарьи','empty-state'));
  }catch{
    if(id===eventLoad)list.replaceChildren(node('p','Не удалось прочитать журнал','empty-state'));
  }
}
$('sync').onclick=()=>busy($('sync'),async()=>{
  try{
    state=await api('/status');applyStatus();await recentEvents();toast('Данные обновлены');
  }catch(error){showOffline();throw error}
});
document.querySelectorAll('[data-quick]').forEach(input=>{
  input.onchange=async()=>{
    const key=input.dataset.quick, value=input.checked;
    input.disabled=true;
    try{
      await api('/settings','PATCH',{[key]:value});
      state.settings[key]=value;
      const field=behaviorInput(key);
      if(field)field.checked=value;
      toast(input.getAttribute('aria-label')+' · '+(value?'включено':'выключено'));
    }catch(error){input.checked=!value;toast(error.message,true)}
    finally{input.disabled=false}
  };
});

function reveal(target){
  if(!target)return;
  for(let el=target;el;el=el.parentElement)if(el.tagName==='DETAILS')el.open=true;
  const area=target.closest('.panel')||target;
  const dest=area.offsetHeight<innerHeight-115?area:target;
  dest.scrollIntoView({block:'start'});
  if(target.matches('input,textarea,select,button'))target.focus({preventScroll:true});
  if(!matchMedia('(prefers-reduced-motion: reduce)').matches)
    dest.animate([{boxShadow:'0 0 0 2px #ff868b'},{boxShadow:'0 0 0 2px transparent'}],{duration:900});
}
async function navigate(name,target){
  await page(name);
  if(currentPage===name && !$('app-shell').hidden)reveal(target);
}
document.querySelectorAll('[data-go]').forEach(btn=>{
  btn.onclick=()=>navigate(btn.dataset.go,$(btn.dataset.target));
});
const searchItems=[];
const normal=s=>s.toLocaleLowerCase().replaceAll('ё','е').replace(/\s+/g,' ').trim();
function indexSettings(){
  for(const button of document.querySelectorAll('.nav-item')){
    const name=button.dataset.page;
    searchItems.push({name,title:titles[name],section:true});
  }
  for(const pane of document.querySelectorAll('.page:not(#page-overview)')){
    const name=pane.id.slice(5);
    const headings=[...pane.querySelectorAll('h2')].filter(el=>el.textContent.trim());
    const jump=node('div',undefined,'page-jumps');
    for(const target of headings){
      const title=target.textContent.trim();
      searchItems.push({name,title,target});
      if(['behavior','connections','telegram','character'].includes(name)){
        const short={'Характер в переписке':'Переписка','Характер в голосовом общении':'Манера речи','Поговори с ней':'Пробный чат','Инициатива и лимиты':'Лимиты','Иногда просто в сети':'Статус онлайн'};
        const btn=node('button',short[title]||title);btn.type='button';
        btn.onclick=()=>reveal(target);jump.append(btn);
      }
    }
    if(jump.children.length>1)pane.querySelector('.page-heading')?.after(jump);
    for(const target of pane.querySelectorAll('label input[id],label select[id],label textarea[id]')){
      const label=target.closest('label');
      if(target.type==='hidden')continue;
      const title=(label.querySelector('strong,span:not(.hint)')?.textContent ||
        [...label.childNodes].filter(n=>n.nodeType===3).map(n=>n.textContent).join(' ')).trim();
      if(title.length>=4 && title.length<95)searchItems.push({name,target,title});
    }
  }
}
addEventListener('DOMContentLoaded',()=>{
  indexSettings();
  api('/auth').then(async data=>{if(data.authenticated)await initialize();else showLogin();}).catch(error=>{$('login-error').textContent='Сервер пока не отвечает. Повтори через минуту';});
});
function findSettings(){
  const result=$('find-results');
  result.replaceChildren();
  const q=normal($('find-input').value).split(' ').filter(Boolean);
  for(const item of searchItems){
    if(!q.length && !item.section)continue;
    if(item.target?.closest('[hidden]'))continue;
    const searchable=normal(item.title+' '+titles[item.name]+' '+(item.target?.id||'').replaceAll('-',' '));
    if(!q.every(term=>searchable.includes(term)))continue;
    const btn=node('button');
    btn.append(node('span',item.title),node('small',item.section?'Раздел':titles[item.name]));
    btn.onclick=()=>{$('palette').close();navigate(item.name,item.target)};
    result.append(btn);
    if(result.children.length>=30)break;
  }
  if(!result.children.length)result.append(node('p','Ничего не найдено. Попробуй другое слово.'));
  result.scrollTop=0;
}
$('finder').onclick=()=>{
  menuOpen(false);$('find-input').value='';findSettings();$('palette').showModal();$('find-input').focus();
};
$('find-close').onclick=()=>$('palette').close();
$('find-input').oninput=findSettings;
$('palette').addEventListener('click',e=>{if(e.target===$('palette'))$('palette').close()});
document.addEventListener('keydown',e=>{
  if(e.key==='Escape')menuOpen(false);
  if((e.metaKey||e.ctrlKey)&&e.code==='KeyK'&&!$('app-shell').hidden&&!document.querySelector('dialog[open]')){
    e.preventDefault();$('finder').click();
  }
  if(!$('palette').open)return;
  const buttons=[...$('find-results').querySelectorAll('button')];
  if(e.key==='Enter'&&e.target===$('find-input')){e.preventDefault();buttons[0]?.click()}
  if(['ArrowDown','ArrowUp'].includes(e.key)){
    e.preventDefault();
    const idx=buttons.indexOf(e.target)+(e.key==='ArrowDown'?1:-1);
    (buttons[idx]||$('find-input')).focus();
  }
});

// Static pixel landscape. Render only when a visible canvas changes size.
function drawNight(canvas){
  const login=canvas.parentElement.id==='login-screen';
  if(!canvas.clientWidth||!canvas.clientHeight)return;
  const unit=login?3:2;
  const w=canvas.width=Math.ceil(canvas.clientWidth/unit), h=canvas.height=Math.ceil(canvas.clientHeight/unit);
  const c=canvas.getContext('2d');
  let seed=93013;
  const random=()=>((seed=(1664525*seed+1013904223)>>>0)/4294967296);
  const n=max=>Math.floor(random()*max);
  function rect(x,y,a,b,color){
    c.fillStyle=color;c.fillRect(Math.floor(x),Math.floor(y),Math.ceil(a),Math.ceil(b));
  }
  function line(x,y,endX,endY,color){
    const steps=Math.ceil(Math.max(Math.abs(x-endX),Math.abs(y-endY),1));
    for(let i=0;i<=steps;i++)rect(x+(endX-x)*i/steps,y+(endY-y)*i/steps,1,1,color);
  }
  const sky=c.createLinearGradient(0,0,0,h*.9);
  ['#221832','#64284c','#c04460','#ff806f','#ffce94'].forEach((col,i)=>sky.addColorStop(i/4,col));
  rect(0,0,w,h,sky);
  const moonX=Math.round(w*(login?(w<300 ? .78 : .76):.76));
  const moonY=Math.round(h*(login ? .215 : w<270 ? .25 : .30));
  const radius=Math.round(Math.min(w*.09,h*(login ? .103 : .172)));
  const glow=c.createRadialGradient(moonX,moonY,radius,moonX,moonY,radius*3.1);
  glow.addColorStop(0,'#ffb7968c');glow.addColorStop(1,'#ffb79600');
  rect(0,0,w,h,glow);
  for(let i=0;i<w*h/370;i++){
    const x=n(w),y=n(h*.56);
    rect(x,y,1,1,random()>.5?'#ffebc999':'#fbe5ff55');
    if(i%14===0){rect(x-1,y,3,1,'#ffdfc8');rect(x,y-2,1,5,'#ffdfc8')}
  }
  for(let dy=-radius;dy<=radius;dy++){
    const half=Math.floor(Math.sqrt(radius*radius-dy*dy));
    rect(moonX-half,moonY+dy,half*2+1,1,dy<radius*.1?'#fff5d5':dy<radius*.6?'#ffe6c0':'#ffcead');
  }
  function cloud(x,y,size,body,edge){
    for(let i=0;i<size;i++){
      const high=Math.max(0,Math.sin(i/size*Math.PI)*(5+3*Math.sin(i/9)+2*Math.cos(i/4)));
      rect(x+i,y-Math.floor(high),1,Math.floor(high)+1,body);
    }
    for(let j=0;j<7;j++)rect(x+n(size),y+n(6),n(size*.55)+5,1,edge);
  }
  for(let i=0;i<w/75;i++)cloud(n(w)-40,h*.37+n(h*.31),30+n(82),'#8c305570','#ffb5958c');
  cloud(moonX-radius*2.7,moonY+radius*.53,radius*1.6,'#fc776caa','#ffb9bca3');
  for(let j=0;j<3;j++){
    const col=['#af4862','#713253','#412444'][j];
    for(let x=0;x<w;x++){
      const y=h*(.68+j*.082+.054*Math.sin(x/34+j*6)+.025*Math.cos(x/15)+.018*Math.sin(x/8))+n(2);
      rect(x,y,1,h,col);
    }
  }
  const lights=['#ffba98','#f994a9','#ffc898','#e29cc1','#ae92de'];
  function buildings(base,color,scale){
    for(let x=-4;x<w;){
      const size=6+n(scale*14),top=base-n(scale*17)-6;
      rect(x,top,size,h,color);
      if(random()>.6)rect(x+2,top-3,4,3,color);
      if(random()>.8){rect(x+4,top-9,1,9,color);rect(x+4,top-9,1,1,'#ff889a')}
      for(let y=top+3;y<h;y+=4)for(let k=x+2;k<x+size-2;k+=4)
        if(random()>.61)rect(k,y,2,1,lights[n(5)]);
      x+=size+1;
    }
  }
  buildings(h*.91,'#3e213e',1);buildings(h*1.03,'#241930',1.45);
  // Lattice radio tower, lit observation decks and aerial.
  const scale=h/110,x=Math.round(w*(login ? .19 : w>310 ? .575 : .53)),y=Math.round(h*.16);
  const tower='#32162f';
  if(w>260 || login){
    for(let k=0;k<94;k++){
      const half=(1+Math.pow(k/75,2.7)*11)*scale;
      for(const side of [-1,1]){
        rect(x+side*half,y+k*scale,scale,scale,tower);
        if(k%7===0)line(x-half,y+k*scale,x+half,y+(k+6)*scale,tower);
        if(k%7===0)line(x+half,y+k*scale,x-half,y+(k+6)*scale,tower);
      }
    }
    for(const [dy,width] of [[22,4],[42,8]]){
      rect(x-width*scale,y+dy*scale,2*width*scale,4*scale,tower);
      rect(x-(width-1)*scale,y+(dy+1)*scale,2*(width-1)*scale,scale,'#ffb880');
    }
    rect(x,y-8*scale,1,10*scale,tower);rect(x,y-9*scale,1,2,'#ff8996');
  }
  const dark='#170f20',pole=Math.round(w*.926);
  for(let i=0;i<3;i++){
    for(let x=0;x<w;x++){
      const ratio=(pole-x)/Math.max(180,w*.54);
      const y=h*(.14+i*.066+ratio*(1.18-i*.10)-.80*ratio*ratio);
      if(ratio<1.6)rect(x,y,1,1,dark);
    }
  }
  rect(pole-1,h*.07,3,h,dark);
  for(let j=0;j<2;j++){
    const y=h*(.14+j*.13);
    rect(pole-10,y,21,2,dark);
    for(const dx of [-8,-4,5,9])rect(pole+dx,y-3,1,4,dark);
  }
  rect(pole+2,h*.33,5,10,dark);
  for(let x=0;x<w;x+=23){rect(x,h*.922,1,h,dark)}
  rect(0,h*.915,w,2,dark);rect(0,h*.975,w,h,dark);
  // Flowering branch in the foreground, clear of the moon and controls.
  const sprig=(dx,dy,length,slope)=>{
    const x=w-dx;
    for(let i=0;i<length;i++){
      const y=dy+Math.round(i*slope+Math.sin(i*.22)*1.3);
      rect(x-i,y,2,Math.max(1,(length-i)*.08),dark);
      if(i<4||random()<.58)continue;
      const side=random()>.5?1:-1;
      const ty=y+side*(4+n(5));
      line(x-i,y,x-i-6,ty,dark);
      for(let j=0;j<7;j++){
        const px=x-i-6+n(9)-5,py=ty+n(7)-4;
        rect(px,py,2+n(3),2+n(2),['#5b1935','#961d3c','#be2844','#eb495b'][n(4)]);
        if(j%3===0)rect(px+1,py+2,2,1,'#ff9490');
      }
    }
  };
  if(w>320||login){
    sprig(0,1,Math.min(89,w*.15),.12);
    sprig(0,9,Math.min(42,w*.07),.46);
  }
}

// Keep the landscape cached. Only the tiny transparent foreground moves.
const motionPreference=matchMedia('(prefers-reduced-motion: reduce)');
const scenes=new Map();
let skyFrame=0, lastFrame=0;
function drift(layer,time){
  const c=layer.getContext('2d'), w=layer.width, h=layer.height;
  c.clearRect(0,0,w,h);
  c.fillStyle='#ffefd2';
  for(let i=0;i<w/23;i++){
    const x=Math.floor(w*((i*.618+.37)%1)), y=Math.floor(h*((i*.173+.09)%.41));
    c.globalAlpha=Math.max(0,Math.sin(time*1.7+i*19))**6*.8;
    c.fillRect(x-1,y,3,1);c.fillRect(x,y-1,1,3);
  }
  const phase=time%14;
  if(phase<1.2){
    for(let j=0;j<26;j++){
      c.globalAlpha=Math.sin(Math.PI*phase/1.2)*(1-j/26)*.9;
      c.fillRect(Math.floor(w*.71-65*phase+j),Math.floor(h*.06+24*phase-j*.37),2,1);
    }
  }
  for(let i=0;i<Math.min(58,Math.ceil(w*h/3700));i++){
    const speed=.7+i%5*.16, t=time*speed;
    const f=(t*8/(h+14)+.382*i)%1;
    const x=Math.round(w*(1-(i*.618+t*14/w)%1)+Math.sin(t*1.2+i)*6);
    const y=Math.round(f*(h+14)-7+Math.sin(i+t*2)*2);
    const tilt=Math.sin(t*2.7+i);
    c.globalAlpha=.5+.38*Math.abs(tilt);
    c.fillStyle=i%3?'#ff8b92':'#ff5169';
    c.fillRect(x,y,2+i%2,1);
    c.fillStyle=i%3?'#ffd3bf':'#ff8b86';
    c.fillRect(x+1,y+Math.round(tilt),2,1);
  }
  c.globalAlpha=1;
}
function tickSky(now){
  if(now-lastFrame>=1000/30-1){
    for(const {layer,visible} of scenes.values())if(visible)drift(layer,now/1000);
    lastFrame=now;
  }
  skyFrame=requestAnimationFrame(tickSky);
}
function syncSky(){
  const moving=!motionPreference.matches&&!document.hidden&&[...scenes.values()].some(s=>s.visible);
  if(moving&&!skyFrame)skyFrame=requestAnimationFrame(tickSky);
  if(!moving&&skyFrame){cancelAnimationFrame(skyFrame);skyFrame=0}
  if(motionPreference.matches)for(const {layer} of scenes.values())
    layer.getContext('2d').clearRect(0,0,layer.width,layer.height);
}
const skyVisibility=new IntersectionObserver(entries=>{
  for(const entry of entries)scenes.get(entry.target).visible=entry.isIntersecting;
  syncSky();
});
const landscapeObserver=new ResizeObserver(entries=>{
  for(const {target} of entries){
    if(!target.clientWidth||!target.clientHeight)continue;
    drawNight(target);
    const {layer}=scenes.get(target);
    layer.width=target.width;layer.height=target.height;
  }
});
document.querySelectorAll('canvas.sky').forEach(canvas=>{
  const layer=document.createElement('canvas');
  layer.className='sky drift';
  layer.setAttribute('aria-hidden','true');
  canvas.after(layer);
  scenes.set(canvas,{layer,visible:false});
  landscapeObserver.observe(canvas);skyVisibility.observe(canvas);
});
motionPreference.addEventListener('change',syncSky);
document.addEventListener('visibilitychange',syncSky);
