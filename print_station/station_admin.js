'use strict';

const queueCategories={meme:'Meme Studio',receipt:'Receipt Designer',awoo:'AWOO Fine',custom_fine:'Custom Fine',calibration:'Calibration'};
const serviceNames={station:'Print Station',display:'Print Pet display',nfc:'NFC service'};
const servicePendingKey='fmi-printpet-service-restart';
let queuePaused=false, queuePolling=false, servicePolling=false;

function queueEntry(job, label){
 const row=document.createElement('div');row.className='queue-entry';
 const title=document.createElement('strong');
 title.textContent=label+' · #'+job.id+' · '+(queueCategories[job.category]??job.category);
 const body=document.createElement('p');body.className='small';
 body.textContent=[job.created?new Date(job.created*1000).toLocaleTimeString():'',
  job.copies>1?'Batch of '+job.copies+' · one copy in this row':'1 copy',
  job.paper_mm!==undefined?job.paper_mm+' mm estimated':'',
  job.duration!==undefined?job.duration+' s active':'',job.phase||'',job.error||''].filter(Boolean).join(' · ');
 row.append(title,body);
 if(job.state==='waiting'){
  const button=document.createElement('button');button.type='button';button.className='secondary';button.textContent='Cancel job #'+job.id;
  button.onclick=()=>queueAction('cancel',job.id);
  row.append(button);
 }
 return row;
}

async function refreshQueue(){
 if(queuePolling||$('#printer-details').hidden||!$('#queue-panel').open)return;
 queuePolling=true;
 try{
  const data=await api('/api/queue');queuePaused=data.paused;
  $('#queue-state').textContent=(data.recovery_required?'Recovery required. Check the Epson before resuming. ':
   data.active?'Active printer transfer. ':
   'Printer '+statusName(data.printer)+'. ')+(data.paused?'Dispatch paused. ':'')+data.waiting.length+' waiting.';
  $('#queue-pause').textContent=data.paused?'Resume dispatch':'Pause dispatch';
  $('#queue-clear').disabled=!data.waiting.length;
  $('#queue-dismiss').disabled=!data.results.length;
  const rows=[...(data.active?[queueEntry(data.active,'Printing')]:[]),
   ...data.rendering.map(job=>queueEntry(job,'Rendering')),
   ...data.waiting.map(job=>queueEntry(job,'Waiting '+job.position)),
   ...data.results.map(job=>queueEntry(job,job.state[0].toUpperCase()+job.state.slice(1)))];
  const list=$('#queue-jobs');
  if(!list.contains(document.activeElement))list.replaceChildren(...rows);
 }catch(error){$('#queue-state').textContent=error.message}
 finally{queuePolling=false}
}
async function queueAction(action,id){
 try{
  const result=await api('/api/queue','POST',{action,id});
  if(result.cancelled)notice(result.cancelled.length+' waiting job(s) cancelled.');
  document.activeElement?.blur();
  await refreshQueue();
 }catch(error){notice(error.message,true);document.activeElement?.blur();await refreshQueue()}
}

function showServiceHealth(data){
 const rows=Object.entries(data.services).map(([key,info])=>{
  const row=document.createElement('li');
  row.textContent=serviceNames[key]+' · '+(info.LoadState==='not-found'?'not installed':
   [info.ActiveState,info.SubState].filter(Boolean).join(' / '));
  return row;
 });
 $('#service-health').replaceChildren(...rows);
 for(const button of $all('[data-restart]'))button.disabled=!data.restart_configured||servicePolling;
}
function pendingService(value){
 try{
  if(value===null)sessionStorage.removeItem(servicePendingKey);
  else if(value)sessionStorage.setItem(servicePendingKey,JSON.stringify(value));
  else return JSON.parse(sessionStorage.getItem(servicePendingKey)||'null');
 }catch{}
}
async function refreshServiceHealth(){
 try{
  const data=await api('/api/services');showServiceHealth(data);
  if(!servicePolling)$('#service-state').textContent=data.restart_configured?'':'Restart authorization is not installed.';
  return data;
 }catch(error){if(!servicePolling)$('#service-state').textContent=error.message;return null}
}
async function waitForService(pending){
 if(servicePolling)return;
 servicePolling=true;
 $('#service-state').textContent='Waiting for Print Pet services to reconnect…';
 $('#service-panel').open=true;
 try{
  while(Date.now()<pending.until){
   await new Promise(resolve=>setTimeout(resolve,1600));
   const status=await refreshServiceHealth();
   if(!status)continue;
   const ok=pending.targets.every(key=>{
    const service=status.services[key];
    return service.ActiveState==='active'&&service.InvocationID&&service.InvocationID!==pending.before[key];
   });
   if(ok){$('#service-state').textContent='Restart verified. The selected services are active.';return}
  }
  $('#service-state').textContent='Restart could not be verified. Refresh service health or check the service journal.';
 }finally{
  servicePolling=false;pendingService(null);
  for(const button of $all('[data-restart]'))button.disabled=false;
  void refreshQueue();
 }
}
function resumeServiceCheck(){
 const pending=pendingService();
 if(pending&&pending.until>Date.now())void waitForService(pending);
}
async function requestServiceRestart(target){
 if(servicePolling)return;
 const current=await refreshServiceHealth();if(!current?.restart_configured)return;
 const targets=target==='all'?Object.keys(serviceNames):[target];
 const label=targets.length===1?serviceNames[target]:'all Print Pet services';
 const mayInterrupt=targets.includes('station');
 if(!confirm('Restart '+label+'?'+(mayInterrupt?' Waiting jobs will be cancelled and eligible pass uses returned.':'')))return;
 const record={targets,before:Object.fromEntries(targets.map(key=>[key,current.services[key].InvocationID])),until:Date.now()+35000};
 pendingService(record);
 try{
  try{await api('/api/services/restart','POST',{target,interrupt:false})}
  catch(error){
   if(error.code!=='active_transfer')throw error;
   if(!confirm(error.message)){pendingService(null);return}
   await api('/api/services/restart','POST',{target,interrupt:true});
  }
 }catch(error){
  if(error.code){
   pendingService(null);$('#service-state').textContent=error.message;return;
  }
  // Restarting the web process can close the request before its response.
  // Only a changed systemd invocation ID proves that the restart occurred.
 }
 await waitForService(record);
}
let ledPanel=null;
function ledLabels(){
 const form=$('#led-form').elements;
 $('#led-brightness').textContent=form.brightness.value+'%';
 $('#led-speed').textContent=form.speed.value/100+'×';
}
function ledRow(mode,look){
 const row=document.createElement('div');row.className='led-row';row.dataset.mode=mode;
 const name=document.createElement('span');name.textContent=ledPanel.states[mode];
 const effect=document.createElement('select');effect.setAttribute('aria-label',name.textContent+' effect');
 for(const [value,info] of Object.entries(ledPanel.effects))effect.add(new Option(info.label,value));
 effect.value=look.effect;
 const colour=document.createElement('input');colour.type='color';colour.value=look.colour;
 colour.setAttribute('aria-label',name.textContent+' colour');
 const button=document.createElement('button');button.type='button';button.className='secondary';button.textContent='Try';
 button.setAttribute('aria-label','Try '+name.textContent);
 const update=()=>{colour.disabled=!ledPanel.effects[effect.value].colour};
 effect.onchange=update;update();
 button.onclick=async()=>{
  try{notice((await api('/api/leds','POST',{preview:{effect:effect.value,colour:colour.value}})).message)}
  catch(error){notice(error.message,true)}
 };
 row.append(name,effect,colour,button);
 return row;
}
function drawLedStates(looks){
 $('#led-states').replaceChildren(...Object.keys(ledPanel.states).map(mode=>ledRow(mode,looks[mode])));
}
function showLeds(data){
 ledPanel=data;
 const form=$('#led-form').elements,current=data.settings;
 form.enabled.checked=current.enabled;form.reverse.checked=current.reverse;
 form.brightness.value=Math.round(current.brightness*100);form.speed.value=Math.round(current.speed*100);
 form.max_milliamps.value=current.max_milliamps;
 ledLabels();drawLedStates(current.states);
 $('#led-state').textContent=!data.installed?'The LED controller is not enabled on this Pi. Run install_leds.sh.':
  data.smooth?'Changes show on the strip about a second after saving.':
  'Effects stop moving after 20 seconds until install_leds.sh has been run again.';
 $('#led-card').hidden=false;
}
async function refreshLeds(){
 try{showLeds(await api('/api/leds'))}catch(error){notice(error.message,true)}
}
async function saveLeds(event){
 event.preventDefault();
 const form=$('#led-form').elements,states={};
 for(const row of $all('.led-row'))states[row.dataset.mode]={effect:row.querySelector('select').value,colour:row.querySelector('input').value};
 try{
  showLeds(await api('/api/leds','POST',{settings:{enabled:form.enabled.checked,reverse:form.reverse.checked,
   brightness:form.brightness.value/100,speed:form.speed.value/100,max_milliamps:Number(form.max_milliamps.value),states}}));
  notice('LED settings saved');
 }catch(error){notice(error.message,true)}
}
function initStationAdmin(){
 $('#led-form').onsubmit=saveLeds;
 $('#led-form').oninput=ledLabels;
 $('#led-defaults').onclick=()=>{drawLedStates(ledPanel.defaults);notice('Default effects loaded. Save to keep them.')};
 $('#queue-panel').ontoggle=()=>{if($('#queue-panel').open)void refreshQueue()};
 $('#queue-refresh').onclick=refreshQueue;
 $('#queue-pause').onclick=()=>queueAction(queuePaused?'resume':'pause');
 $('#queue-clear').onclick=()=>{if(confirm('Cancel all waiting jobs? The active print will continue.'))queueAction('clear_waiting')};
 $('#queue-dismiss').onclick=()=>queueAction('clear_results');
 $('#service-panel').ontoggle=()=>{if($('#service-panel').open)void refreshServiceHealth()};
 $('#service-refresh').onclick=refreshServiceHealth;
 for(const button of $all('[data-restart]'))button.onclick=()=>requestServiceRestart(button.dataset.restart);
 setInterval(()=>{if(location.hash==='#settings')void refreshQueue()},2200);
}
