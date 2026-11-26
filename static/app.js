'use strict';
const $=s=>document.querySelector(s);
const esc=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const euro=c=>new Intl.NumberFormat('sk-SK',{style:'currency',currency:'EUR'}).format(c/100);
const when=s=>new Intl.DateTimeFormat('sk-SK',{dateStyle:'medium',timeStyle:'short',timeZone:'Europe/Bratislava'}).format(new Date(s));
const roles={admin:'Správca',writer:'Zapisovateľ',accountant:'Účtovníctvo · čítanie a export'};
const types={invoice:'Úhrada faktúry',refund:'Náhrada výdavku',transfer:'Prevod / dotácia',other:'Iný pohyb',opening:'Počiatočný stav',reversal:'Storno'};
let user,csrf,state,view='movements',operation=null,allRows=[],busy=false,pending=null,duplicateIds=[],toastTimer,loadVersion=0;
let access={companies:[],cashbooks:[]},selectedCashbookId=null,selectionVersion=0,adminOpen=false,adminData=null;
const adminPending=new Map();
class APIError extends Error{constructor(data,status){super(data.error||'Operácia sa nepodarila.');this.data=data;this.status=status;}}
async function api(path,body,key,cashbookId=selectedCashbookId){
 const options={credentials:'same-origin',headers:cashbookId?{'X-Cashbook-ID':String(cashbookId)}:{}};
 if(body!==undefined){options.method='POST';options.headers={...options.headers,'Content-Type':'application/json','X-KBM-Request':'1','X-CSRF-Token':csrf||'',...(key?{'Idempotency-Key':key}:{})};options.body=JSON.stringify(body);}
 let response;
 try{response=await fetch(path,options);}catch(e){throw new APIError({error:'Spojenie sa prerušilo. Stav zápisu je neistý. Použite rovnaké odoslanie znova; po obnovení stránky najprv skontrolujte históriu.',code:'NETWORK'},0);}
 let data;
 try{data=await response.json();}catch(e){throw new APIError({error:'Odpoveď servera sa nepodarilo overiť. Stav zápisu je neistý. Zopakujte rovnaké odoslanie; po obnovení stránky najprv skontrolujte históriu.',code:'NETWORK'},0);}
 if(!response.ok){if(response.status===401&&path!='/api/login'){showLogin();}throw new APIError(data,response.status);}
 return data;
}
function notify(message){clearTimeout(toastTimer);$('#toast').textContent=message;$('#toast').hidden=false;toastTimer=setTimeout(()=>$('#toast').hidden=true,6500);}
function showLogin(){$('#login').hidden=false;$('#app').hidden=true;user=null;csrf=null;selectedCashbookId=null;state=null;allRows=[];selectionVersion++;loadVersion++;adminOpen=false;adminData=null;adminPending.clear();$('#admin-panel').hidden=true;$('#user-form').reset();$('#toast').hidden=true;clearTimeout(toastTimer);$('#modal').close();operation=null;pending=null;}
async function enter(data){user=data.user;csrf=data.csrf;$('#login').hidden=true;$('#app').hidden=false;$('#user-name').textContent=user.display_name;$('#user-role').textContent=roles[user.role];$('#actions').hidden=user.role==='accountant';$('#export').hidden=user.role==='writer';$('#admin-toggle').hidden=user.role!=='admin';await reload();}
function pageError(message){$('#page-error').textContent=message;$('#page-error').hidden=!message;}
function selectedCashbook(){return access.cashbooks.find(c=>c.id===selectedCashbookId);}
function renderAccess(){
 const selected=selectedCashbook();
 $('#company-select').innerHTML=access.companies.map(c=>`<option value="${c.id}" ${c.id===selected?.company_id?'selected':''}>${esc(c.name)}</option>`).join('');
 $('#cashbook-select').innerHTML=access.cashbooks.filter(c=>c.company_id===selected?.company_id).map(c=>`<option value="${c.id}" ${c.id===selectedCashbookId?'selected':''}>${esc(c.name)}</option>`).join('');
 $('#company-select').disabled=!access.companies.length||busy||!!pending;
 $('#cashbook-select').disabled=!selected||busy||!!pending;
 $('#cashbook-context').textContent=selected?`${selected.company_name} · ${selected.name}`:'Prístup k pokladniam prideľuje správca.';
 $('#cashbook-content').hidden=!selected||adminOpen;$('#no-access').hidden=!!selected||adminOpen;
 $('.cashbook-switcher').hidden=adminOpen;
}
async function reload(){
 const ticket=++selectionVersion;loadVersion++;state=null;allRows=[];$('#history').innerHTML='';$('#balance').textContent='—';
 for(const id of ['income','expense','count','opening','export'])$('#'+id).disabled=true;
 try{
  pageError('');const available=await api('/api/access');if(ticket!==selectionVersion||!user)return;
  access=available;if(!access.cashbooks.some(c=>c.id===selectedCashbookId))selectedCashbookId=access.cashbooks[0]?.id||null;
  renderAccess();if(!selectedCashbookId)return;
  const cashbookId=selectedCashbookId;const summary=await api('/api/summary',undefined,undefined,cashbookId);
  if(ticket!==selectionVersion||cashbookId!==selectedCashbookId)return;state=summary;
  if(!$('#filter-month').value)$('#filter-month').value=state.today.slice(0,7);renderSummary();$('#opening').disabled=false;$('#export').disabled=false;await loadHistory();
 }catch(e){if(ticket!==selectionVersion)return;pageError(e.message);if(e.data?.code==='CASHBOOK_ACCESS'){$('#cashbook-content').hidden=true;$('#no-access').hidden=false;}}
}
function renderSummary(){
 $('#balance').textContent=euro(state.balance_cents);$('#balance-id').textContent=state.initialized?`Po pohybe #${state.ledger_through}`:'Kasa neotvorená';
 $('#opening-notice').hidden=state.initialized;$('#opening').hidden=user.role!=='admin';
 for(const id of ['income','expense','count'])$('#'+id).disabled=!state.initialized;
 const c=state.last_count;
 if(!c){$('#count-tag').textContent='Bez prepočtu';$('#count-tag').className='status-tag';$('#last-count').innerHTML='<p>Zatiaľ nebol uložený fyzický prepočet.</p>';return;}
 const d=c.actual_cents-c.expected_cents;
 $('#count-tag').textContent=d?'Rozdiel na preverenie':'Stav pri prepočte sedel';$('#count-tag').className='status-tag '+(d?'warn':'ok');
 $('#last-count').innerHTML=`<div class="count-values"><div><small>Evidované vtedy</small><strong>${esc(euro(c.expected_cents))}</strong></div><div><small>Fyzicky v kase</small><strong>${esc(euro(c.actual_cents))}</strong></div><div><small>Rozdiel</small><strong class="${d?'negative':'positive'}">${esc(euro(d))}</strong></div></div><p class="count-meta">${esc(when(c.created_at))} · ${esc(c.author)}${state.ledger_through>c.ledger_through?'<br>Od tohto prepočtu pribudli ďalšie pohyby.':''}</p>`;
}
async function loadHistory(){
 if(!state||!selectedCashbookId)return;
 const ticket=++loadVersion;
 const cashbookId=selectedCashbookId;
 $('#book-title').textContent=view==='counts'?'Fyzické prepočty':'Pokladničná kniha';
 $('#book-subtitle').textContent=view==='counts'?'Prepočet zachová skutočný stav a rozdiel k okamihu kontroly.':'Každý zápis má svojho autora a čas.';
 $('#direction-filter').hidden=view==='counts';$('#search-filter').hidden=view==='counts';
 if(view==='counts'){
  const data=await api('/api/counts');if(ticket!==loadVersion||cashbookId!==selectedCashbookId)return;
  const rows=data.counts.filter(c=>!$('#filter-month').value||c.business_day.startsWith($('#filter-month').value));
  $('#history').innerHTML=rows.length?'<div class="count-list">'+rows.map(c=>{let d=c.actual_cents-c.expected_cents;return `<article class="count-item"><div class="count-item-header"><strong>${esc(when(c.created_at))}</strong><span class="status-tag ${d?'warn':'ok'}">${d?'Rozdiel':'Sedí'}</span></div><div class="count-values"><div><small>Evidované</small><strong>${esc(euro(c.expected_cents))}</strong></div><div><small>Fyzicky</small><strong>${esc(euro(c.actual_cents))}</strong></div><div><small>Rozdiel</small><strong class="${d?'negative':'positive'}">${esc(euro(d))}</strong></div></div><p>${esc(c.author)} · po pohybe #${c.ledger_through}${c.note?'<br>'+esc(c.note):''}</p></article>`;}).join('')+'</div>':'<div class="empty"><strong>Žiadne prepočty v tomto mesiaci</strong>Uložené kontroly hotovosti sa zobrazia tu.</div>';return;
 }
 const query=new URLSearchParams({month:$('#filter-month').value,direction:$('#filter-direction').value,q:$('#filter-q').value});
 const data=await api('/api/movements?'+query);if(ticket!==loadVersion||cashbookId!==selectedCashbookId)return;allRows=data.movements;
 if(!allRows.length){$('#history').innerHTML='<div class="empty"><strong>Žiadne pohyby pre tento výber</strong>Zmeňte filter alebo zaznamenajte prvý pohyb.</div>';return;}
 $('#history').innerHTML=`<table class="ledger-table"><thead><tr><th>Interné ID</th><th>Dátum a autor</th><th>Pohyb a dôvod</th><th>Suma / stav po pohybe</th></tr></thead><tbody>${allRows.map(row=>{
 const positive=row.amount_cents>=0;let pill=row.category==='reversal'?'reverse':positive?'in':'out';
 const details=[['Interné ID',row.internal_id],['Záznam UTC',row.created_at],['Faktúra',row.invoice_ref],['Zdroj dokladu',row.document_scope],['Hotovostný doklad',row.document_ref],['Pôvodný nákup',row.receipt_date],['Storno pohybu',row.reversal_of?`KP-${String(row.reversal_of).padStart(6,'0')}`:''],['Stornované pohybom',row.reversed_by?`KP-${String(row.reversed_by).padStart(6,'0')}`:''],['Rozlíšené duplicity',row.duplicate_ids.join(', ')],['Zdôvodnenie rozlíšenia',row.duplicate_reason]];
 const files=row.attachments.map(a=>a.can_read?`<a href="/api/attachments/${a.id}?cashbook_id=${cashbookId}" download>Doklad: ${esc(a.filename)}</a>`:`<small>Príloha: ${esc(a.filename)} · dostupná správcovi a účtovníctvu</small>`).join('');
 return `<tr><td><span class="record-id">${esc(row.internal_id)}</span></td><td>${esc(when(row.created_at))}<small>${esc(row.author)}</small></td><td class="movement-description"><span class="pill ${pill}">${esc(types[row.category])}${row.reversed_by?' · stornované':''}</span><p><strong>${esc(row.reason)}</strong><small>${esc([row.party,row.invoice_ref].filter(Boolean).join(' · '))}</small></p><details><summary>Detail${row.attachments.length?' · '+row.attachments.length+' príloha':''}</summary><dl>${details.filter(d=>d[1]).map(d=>`<dt>${esc(d[0])}</dt><dd>${esc(d[1])}</dd>`).join('')}</dl>${files}${user.role==='admin'&&!row.reversed_by&&!['opening','reversal'].includes(row.category)?`<button class="text-button reverse-button" data-id="${row.id}">Stornovať s dôvodom</button>`:''}</details></td><td><span class="amount ${positive?'positive':'negative'}">${positive&&row.amount_cents?'+':''}${esc(euro(row.amount_cents))}</span><small>Stav ${esc(euro(row.balance_after))}</small></td></tr>`;
 }).join('')}</tbody></table><p class="result-count">${allRows.length} pohybov · zobrazené od najnovšieho</p>`;
}
function cents(value){const s=String(value).trim();if(!/^\d+(?:[.,]\d{1,2})?$/.test(s))throw new Error('Zadajte sumu napríklad 35,00; najviac dve desatinné miesta.');const [a,b='']=s.replace(',','.').split('.');const n=Number(a)*100+Number(b.padEnd(2,'0'));if(!Number.isSafeInteger(n)||n>10000000000)throw new Error('Suma je príliš vysoká.');return n;}
function field(name,label,required=false,other=''){return `<label ${other.includes('full')?'class="full"':''}>${label}<input name="${name}" ${required?'required':''} maxlength="${name==='reason'?600:160}" ${other.replace('full','')}></label>`;}
function openOperation(kind,row){
 if(busy||pending||!state)return;operation={kind,row,through:state.ledger_through,cashbookId:selectedCashbookId};duplicateIds=[];$('#duplicate-panel').hidden=true;$('#duplicate-reason').value='';$('#duplicate-confirm').checked=false;$('#modal-error').textContent='';$('#save-modal').textContent='Uložiť pohyb';
 const title={income:'Príjem hotovosti',expense:'Výdaj hotovosti',count:'Fyzický prepočet kasy',opening:'Potvrdiť počiatočný stav',reverse:'Stornovať pohyb'}[kind];$('#modal-title').textContent=title;
 let html=`<div class="form-info">${esc(selectedCashbook().company_name)} · ${esc(selectedCashbook().name)}<br>Evidovaný zostatok: <strong>${esc(euro(state.balance_cents))}</strong></div><div class="form-grid">`;
 if(['income','expense'].includes(kind)){
  html+=field('amount','Suma v EUR',true,'class="amount-input" inputmode="decimal" placeholder="0,00" full');
  html+=`<label class="full">Druh pohybu<select name="category">${(kind==='income'?['invoice','transfer','other']:['refund','transfer','other']).map(c=>`<option value="${c}">${types[c]}</option>`).join('')}</select></label>`;
  html+=field('reason','Dôvod pohybu',true,'full placeholder="Za čo hotovosť prijímame alebo vydávame"');
  html+=field('party',kind==='income'?'Od koho':'Komu vyplácame',true,'full');
  html+=field('invoice_ref','Číslo faktúry',kind==='income','full maxlength="100" placeholder="Pri úhrade faktúry je povinné"');
  html+=`<p class="field-help full">Jedna faktúra môže mať viac čiastkových úhrad. Konkrétny hotovostný doklad identifikujte samostatne.</p>`;
  html+=field('document_scope','Zdroj dokladu (firma / kasa / rok / rad)',false,'full placeholder="Napr. TEST obchod / kasa A / 2026 / P"');
  html+=field('document_ref','Referencia hotovostného dokladu',false,'full maxlength="100" placeholder="Číslo už existujúceho dokladu"');
  html+=`<label class="full" id="receipt-date-field">Dátum pôvodného nákupu (voliteľné)<input name="receipt_date" type="date"><small>Pohyb sa uloží dnešným časom skutočného prijatia alebo vyplatenia. Dátum nákupu ho nemení.</small></label><label class="full">Fotka alebo PDF bločka (voliteľné)<input name="attachments" class="file-input" type="file" accept="image/jpeg,image/png,image/webp,application/pdf" multiple><small>Najviac 3 súbory, každý do 5 MB, spolu do 8 MB. Zapisovateľ má prístup k vlastným prílohám.</small></label>`;
 }else if(kind==='count'){
  html+=field('actual','Fyzicky napočítaná hotovosť v EUR',true,'class="amount-input" inputmode="decimal" placeholder="0,00" full');
  html+=`<label class="full">Poznámka k prepočtu<textarea name="note" maxlength="600" placeholder="Prípadný rozdiel ponechajte na preverenie"></textarea></label><p class="form-info full">Prepočet uloží stav k pohybu #${state.ledger_through}. Rozdiel <strong>nemení pokladničnú knihu</strong>. Počas prepočtu pozastavte fyzické presuny.</p>`;$('#save-modal').textContent='Uložiť prepočet';
 }else if(kind==='opening'){
  html+=field('amount','Počiatočný fyzický stav v EUR',true,'class="amount-input" inputmode="decimal" placeholder="0,00" full');
  html+=field('reason','Identifikácia kasy a poznámka',true,'full placeholder="Napr. TEST: zásuvka A, počiatočný prepočet"');
  html+=`<label class="check-label full"><input name="confirmed" type="checkbox" required>Potvrdzujem fyzicky napočítaný stav jednej konkrétnej zásuvky alebo trezoru.</label><p class="audit-note full">Tento stav je jednorazový a nemenný. V tomto lokálnom teste používajte fiktívne údaje.</p>`;$('#save-modal').textContent='Potvrdiť počiatočný stav';
 }else{
  html+=`<p class="form-info full">${esc(row.internal_id)} · ${esc(row.reason)}<br>Pôvodne ${esc(euro(row.amount_cents))}; storno vytvorí nový pohyb <strong>${esc(euro(-row.amount_cents))}</strong>.</p><label class="full">Dôvod storna<textarea name="reason" required minlength="8" maxlength="600" placeholder="Vysvetlite chybu v pôvodnom zápise"></textarea></label><p class="audit-note full">Pôvodný zápis zostane zachovaný. Ak hotovosť už reálne odišla, nesprávnu sumu najprv preverte so správcom.</p>`;$('#save-modal').textContent='Potvrdiť storno';
 }
 $('#modal-fields').innerHTML=html+'</div>';$('#modal').showModal();
 if(['income','expense'].includes(kind))updateCategory();
 setTimeout(()=>$('#modal-fields input, #modal-fields textarea')?.focus(),0);
}
function updateCategory(){const f=$('#operation-form'),cat=f.elements.category.value;f.elements.party.required=['invoice','refund'].includes(cat);f.elements.invoice_ref.required=cat==='invoice';$('#receipt-date-field').hidden=cat!=='refund';}
function closeModal(){if(busy||pending)return;$('#modal').close();operation=null;}
async function filesPayload(files){const values=[];if(files.length>3)throw new Error('Priložte najviac 3 súbory.');let total=0;for(const f of files){total+=f.size;if(f.size>5*1024*1024||total>8*1024*1024)throw new Error('Prílohy: najviac 5 MB každý súbor, spolu 8 MB.');const bytes=new Uint8Array(await f.arrayBuffer());let str='';for(let start=0;start<bytes.length;start+=16384)str+=String.fromCharCode(...bytes.subarray(start,start+16384));values.push({filename:f.name,data:btoa(str)});}return values;}
function setBusy(value){busy=value;$('#save-modal').disabled=value;$('#cancel-modal').disabled=value||!!pending;$('#close-modal').disabled=value||!!pending;}
$('#operation-form').addEventListener('submit',async event=>{
 event.preventDefault();if(busy)return;setBusy(true);$('#modal-error').textContent='';
 try{
  if(!pending){
   const f=event.currentTarget,fd=new FormData(f);let body={},path='';
   if(operation.kind==='count'){body={actual_cents:cents(fd.get('actual')),note:fd.get('note'),ledger_through:operation.through};path='/api/counts';}
   else if(operation.kind==='opening'){body={amount_cents:cents(fd.get('amount')),reason:fd.get('reason'),confirmed:f.elements.confirmed.checked};path='/api/opening';}
   else if(operation.kind==='reverse'){body={reason:fd.get('reason')};path=`/api/movements/${operation.row.id}/reverse`;}
   else{body={amount_cents:cents(fd.get('amount')),direction:operation.kind==='income'?'in':'out',category:fd.get('category'),reason:fd.get('reason'),party:fd.get('party'),invoice_ref:fd.get('invoice_ref'),document_scope:fd.get('document_scope'),document_ref:fd.get('document_ref'),receipt_date:fd.get('category')==='refund'?fd.get('receipt_date'):'',attachments:await filesPayload(f.elements.attachments.files)};path='/api/movements';
    if(duplicateIds.length){if(!$('#duplicate-confirm').checked||$('#duplicate-reason').value.trim().length<12)throw new Error('Overte odlišný skutočný pohyb a uveďte dôvod rozlíšenia (aspoň 12 znakov).');body.duplicate_ids=duplicateIds;body.duplicate_reason=$('#duplicate-reason').value.trim();}
   }
   pending={path,body,key:crypto.randomUUID(),cashbookId:operation.cashbookId};
  }
  const result=await api(pending.path,pending.body,pending.key,pending.cashbookId);pending=null;
  const msg=operation.kind==='count'?`Prepočet uložený. Rozdiel ${euro(result.difference_cents)}; kniha zostala bez zmeny.`:'Pohyb bol uložený. '+(result.warnings||[]).join(' ');
  setBusy(false);closeModal();await reload();notify(msg);
 }catch(e){
  if(e.data?.code==='NETWORK'){
   $('#modal-error').textContent=e.message;$('#save-modal').textContent='Zopakovať rovnaké odoslanie';
   for(const el of $('#modal-fields').querySelectorAll('input,select,textarea'))el.disabled=true;
  }else{
   pending=null;$('#modal-error').textContent=e.message;
   if(e.data?.code==='DUPLICATE_DOCUMENT'){duplicateIds=e.data.duplicate_ids;$('#duplicate-panel').hidden=false;$('#duplicate-message').textContent='Existujúce pohyby: '+duplicateIds.map(id=>'KP-'+String(id).padStart(6,'0')).join(', ')+'. Zostatok sa nezmenil.';$('#duplicate-confirm').checked=false;$('#duplicate-panel').scrollIntoView({block:'nearest'});}
  }
 }finally{setBusy(false);}
});
$('#operation-form').addEventListener('change',e=>{if(e.target.name==='category')updateCategory();if(['document_ref','document_scope'].includes(e.target.name)){duplicateIds=[];$('#duplicate-panel').hidden=true;}});
$('#close-modal').onclick=closeModal;$('#cancel-modal').onclick=closeModal;$('#modal').addEventListener('cancel',e=>{if(busy||pending)e.preventDefault();else operation=null;});
$('#income').onclick=()=>openOperation('income');$('#expense').onclick=()=>openOperation('expense');$('#count').onclick=()=>openOperation('count');$('#opening').onclick=()=>openOperation('opening');
$('#history').addEventListener('click',e=>{const b=e.target.closest('.reverse-button');if(b)openOperation('reverse',allRows.find(r=>r.id===Number(b.dataset.id)));});
$('#login-form').onsubmit=async e=>{e.preventDefault();const b=e.currentTarget.querySelector('button');b.disabled=true;$('#login-error').textContent='';try{const f=new FormData(e.currentTarget);await enter(await api('/api/login',{username:f.get('username'),password:f.get('password')}));e.target.reset();}catch(err){$('#login-error').textContent=err.message;}finally{b.disabled=false;}};
$('#logout').onclick=async()=>{if(busy||pending||adminPending.size){notify('Najprv dokončite rozpracované odoslanie.');return;}try{await api('/api/logout',{});$('#modal').close();showLogin();}catch(e){pageError(e.message);}};
$('#refresh').onclick=()=>adminOpen?loadAdmin().catch(e=>pageError(e.message)):reload();
$('#company-select').onchange=()=>{if(busy||pending||operation){renderAccess();return;}const companyId=Number($('#company-select').value);selectedCashbookId=access.cashbooks.find(c=>c.company_id===companyId)?.id||null;reload();};
$('#cashbook-select').onchange=()=>{if(busy||pending||operation){renderAccess();return;}selectedCashbookId=Number($('#cashbook-select').value);reload();};
for(const el of document.querySelectorAll('[data-view]'))el.onclick=()=>{if(adminPending.size)return;view=el.dataset.view;document.querySelectorAll('[data-view]').forEach(x=>x.classList.toggle('active',x.dataset.view===view));if(adminOpen)toggleAdmin(false);else loadHistory().catch(e=>pageError(e.message));};
for(const id of ['filter-month','filter-direction'])$('#'+id).addEventListener('change',()=>loadHistory().catch(e=>pageError(e.message)));
let searchTimer;$('#filter-q').addEventListener('input',()=>{clearTimeout(searchTimer);searchTimer=setTimeout(()=>loadHistory().catch(e=>pageError(e.message)),220);});
$('#export').onclick=async()=>{const b=$('#export'),cashbookId=selectedCashbookId,month=$('#filter-month').value;if(!cashbookId)return;b.disabled=true;try{const res=await fetch('/api/export?month='+encodeURIComponent(month)+'&cashbook_id='+cashbookId);if(!res.ok)throw new Error((await res.json()).error);const blob=await res.blob(),url=URL.createObjectURL(blob),a=document.createElement('a');a.href=url;a.download=`KBM-pokladna-${cashbookId}-${month}.zip`;a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);notify('Mesačný balík vybranej pokladne je pripravený.');}catch(e){pageError(e.message);}finally{b.disabled=false;}};

function companyChecks(companies,checked=[]){return companies.map(c=>`<label class="check-label"><input type="checkbox" name="company_ids" value="${c.id}" ${checked.includes(c.id)?'checked':''}>${esc(c.name)}</label>`).join('');}
function renderAdmin(){
 const data=adminData;
 $('#company-list').innerHTML=data.companies.map(c=>`<div class="company-row"><strong>${esc(c.name)}</strong><span>${data.cashbooks.filter(b=>b.company_id===c.id).map(b=>esc(b.name)).join(' · ')}</span></div>`).join('');
 const companySelect=$('#cashbook-form').elements.company_id,previous=companySelect.value;
 companySelect.innerHTML=data.companies.map(c=>`<option value="${c.id}">${esc(c.name)}</option>`).join('');if(data.companies.some(c=>String(c.id)===previous))companySelect.value=previous;
 $('#new-user-companies').innerHTML=companyChecks(data.companies);
 $('#user-access-list').innerHTML=data.users.map(person=>`<form id="access-user-${person.id}" class="user-access-row" data-user-id="${person.id}"><div><strong>${esc(person.display_name)}</strong><small>${esc(person.username)} · ${esc(roles[person.role])}${person.active?'':' · neaktívny'}</small></div>${person.role==='admin'?'<p class="field-help">Prístup ku všetkým firmám a pokladniam.</p>':`<fieldset class="company-checks"><legend>Firmy pre ${esc(person.display_name)}</legend>${companyChecks(data.companies,person.company_ids)}</fieldset><button type="submit" class="secondary">Uložiť prístup pre ${esc(person.username)}</button>`}</form>`).join('');
 for(const f of $('#user-access-list').querySelectorAll('form'))if(f.dataset.userId)f.onsubmit=e=>{e.preventDefault();const body={company_ids:new FormData(f).getAll('company_ids').map(Number)};submitAdmin(f,`/api/admin/users/${f.dataset.userId}/companies`,body,'Prístup používateľa bol uložený.');};
}
async function loadAdmin(){if(user?.role!=='admin')return;adminData=await api('/api/admin');if(user?.role==='admin')renderAdmin();}
function setAdminLocked(locked){for(const el of $('#admin-panel').querySelectorAll('input,select,button'))el.disabled=locked;$('#admin-toggle').disabled=locked;$('#refresh').disabled=locked;}
async function submitAdmin(form,path,body,message){
 if(form.dataset.saving==='1')return;
 const other=[...adminPending.keys()].find(id=>id!==form.id);if(other){$('#admin-error').textContent='Najprv zopakujte nedokončené odoslanie.';return;}
 form.dataset.saving='1';setAdminLocked(true);$('#admin-error').textContent='';$('#admin-status').textContent='';
 if(!adminPending.has(form.id))adminPending.set(form.id,{path,body,key:crypto.randomUUID()});
 const request=adminPending.get(form.id);
 try{
  await api(request.path,request.body,request.key);
 }catch(e){
  if(e.data?.code==='NETWORK'&&user){const submit=form.querySelector('button[type="submit"]');submit.disabled=false;submit.textContent='Zopakovať rovnaké odoslanie';}
  else{adminPending.delete(form.id);setAdminLocked(false);}
  $('#admin-error').textContent=e.message;
  return;
 }finally{form.dataset.saving='0';}
 adminPending.delete(form.id);form.reset();setAdminLocked(false);$('#admin-status').textContent=message;notify(message);
 try{await loadAdmin();await reload();}catch(e){$('#admin-error').textContent='Zmena bola uložená. Prehľad sa nepodarilo obnoviť; použite Obnoviť stav. '+e.message;}
}
async function toggleAdmin(open){
 if(adminPending.size){$('#admin-error').textContent='Najprv zopakujte nedokončené odoslanie.';return;}
 adminOpen=open;$('#admin-panel').hidden=!open;$('#admin-toggle').setAttribute('aria-expanded',String(open));renderAccess();
 if(open){try{$('#admin-error').textContent='';$('#admin-status').textContent='';await loadAdmin();$('#admin-title').scrollIntoView({block:'start'});}catch(e){$('#admin-error').textContent=e.message;}}
 else await reload();
}
$('#admin-toggle').onclick=()=>toggleAdmin(!adminOpen);$('#admin-close').onclick=()=>toggleAdmin(false);
$('#company-form').onsubmit=e=>{e.preventDefault();submitAdmin(e.currentTarget,'/api/admin/companies',{name:e.currentTarget.elements.name.value},'Firma a jej hlavná pokladňa boli vytvorené.');};
$('#cashbook-form').onsubmit=e=>{e.preventDefault();const f=e.currentTarget;submitAdmin(f,'/api/admin/cashbooks',{company_id:Number(f.elements.company_id.value),name:f.elements.name.value},'Pokladňa bola vytvorená. Počiatočný stav potvrdíte v jej prehľade.');};
$('#user-form').onsubmit=e=>{e.preventDefault();const f=e.currentTarget,fd=new FormData(f);submitAdmin(f,'/api/admin/users',{username:fd.get('username'),display_name:fd.get('display_name'),password:fd.get('password'),role:fd.get('role'),company_ids:fd.getAll('company_ids').map(Number)},'Používateľ bol vytvorený s vybraným prístupom.');};
(async()=>{try{await enter(await api('/api/me'));}catch(e){showLogin();if(e.status!==401)$('#login-error').textContent=e.message;}})();
