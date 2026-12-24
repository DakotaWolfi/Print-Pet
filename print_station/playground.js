'use strict';

let studioSelection=new Set(), drawingGesture=null;
const stampPresets=['WARNING','APPROVED','REJECTED','GUILTY','CONFIDENTIAL','TOP SECRET','CERTIFIED','OUT OF ORDER','DO NOT BOOP','BOOP AUTHORIZED','AWOO DETECTED'];
const fieldTools=new Set(['black','white','erase','line']);
let stickerAssets={};
let paperAllowance={feed_mm:0,cutter_mm:0};

function selectedLayers({movable=false}={}){
 const items=artwork.objects.filter(item=>studioSelection.has(item.id));
 if(!movable)return items;
 const blocked=new Set(items.filter(item=>item.group&&(item.locked||item.hidden)).map(item=>item.group));
 return items.filter(item=>!item.locked&&!item.hidden&&!blocked.has(item.group));
}

function setStudioSelection(ids,primary=null){
 studioSelection=new Set(ids);
 selected=primary&&studioSelection.has(primary)?primary:[...studioSelection].at(-1)??null;
}

function adjustStudioSelection(id,extend=false,solo=false,retain=false){
 const item=artwork.objects.find(layer=>layer.id===id);
 if(!item){setStudioSelection([]);return}
 if(retain&&!extend&&studioSelection.has(id)){selected=id;return}
 const members=item.group&&!solo?artwork.objects.filter(layer=>layer.group===item.group).map(layer=>layer.id):[id];
 const next=new Set(extend?studioSelection:[]);
 const remove=extend&&members.every(member=>next.has(member));
 for(const member of members)if(remove)next.delete(member);else next.add(member);
 setStudioSelection(next,id);
}

function replaceSelectedLayers(items){
 const changes=new Map(items.map(item=>[item.id,item]));
 commitStudio({...artwork,objects:artwork.objects.map(item=>changes.get(item.id)||item)});
}

function transformSelection(items){
 const members=new Set(items.map(item=>item.id));
 const transformed=items.map(item=>{
  const next={...item,x:Math.round(item.x*100)/100,y:Math.round(item.y*100)/100};
  if(studioGeometryLimits().some(([key,min,max])=>!Number.isFinite(next[key])||next[key]<min||next[key]>max))return null;
  return next;
 });
 if(transformed.some(item=>!item)||artwork.objects.filter(item=>!members.has(item.id)).concat(transformed)
   .reduce((sum,item)=>sum+item.w*item.h,0)>studioLimits.max_layer_pixels){
  notice('Selection exceeds the workspace or layer size limit.',true);renderStudio();return;
 }
 if(studioOptions.prevent){
  const outsiders=artwork.objects.filter(item=>!members.has(item.id)&&!item.hidden);
  const intersects=(a,b)=>a.left<b.right&&b.left<a.right&&a.top<b.bottom&&b.top<a.bottom;
  if(transformed.some(item=>outsiders.some(other=>intersects(boxFor(item),boxFor(other))&&
     !intersects(boxFor(artwork.objects.find(old=>old.id===item.id)),boxFor(other))))){
   renderStudio();return notice('Selection would overlap another layer.',true);
  }
 }
 replaceSelectedLayers(transformed);
}

function groupStudio(ungroup=false){
 const items=selectedLayers();
 if(items.length<2&&!ungroup)return;
 const group=ungroup?undefined:studioId();
 const groups=new Set(ungroup?items.map(item=>item.group).filter(Boolean):[]);
 replaceSelectedLayers(artwork.objects.filter(item=>studioSelection.has(item.id)||groups.has(item.group)).map(item=>({...item,group})));
}

function duplicateStudioSelection(){
 const items=selectedLayers(),groups=new Map();
 if(!items.length||artwork.objects.length+items.length>studioMaxObjects)return notice('This design has reached the layer limit.',true);
 const offsetY=studioOptions.prevent?studioLength()-Math.min(...items.map(item=>boxFor(item).top))+6:18;
 const copies=items.map(item=>{
  if(item.group&&!groups.has(item.group))groups.set(item.group,studioId());
  return {...item,id:studioId(),x:item.x+14,y:item.y+offsetY,group:groups.get(item.group),locked:false};
 });
 if(copies.some(item=>studioGeometryLimits().some(([key,min,max])=>item[key]<min||item[key]>max))||
    layerPixels(null)+copies.reduce((sum,item)=>sum+item.w*item.h,0)>studioLimits.max_layer_pixels)
  return notice('There is no room to duplicate these layers.',true);
 commitStudio({...artwork,objects:[...artwork.objects,...copies]},copies.at(-1).id,{ids:copies.map(item=>item.id)});
}

function arrangeStudio(mode){
 const items=selectedLayers({movable:true});
 if(items.length<2)return;
 const boxes=items.map(item=>({...boxFor(item),x:item.x,y:item.y}));
 if(mode.startsWith('spread-')){
  const index=mode.at(-1),ordered=[...items].sort((a,b)=>a[index]-b[index]);
  if(ordered.length<3)return notice('Select three or more movable layers to distribute.',true);
  const first=ordered[0][index],distance=ordered.at(-1)[index]-first;
  transformSelection(ordered.map((item,i)=>({...item,[index]:first+i*distance/(ordered.length-1)})));
 }else{
  const key=['left','right','x'].includes(mode)?'x':'y';
  const values=boxes.map(box=>box[mode]);
  const target=['right','bottom'].includes(mode)?Math.max(...values):['x','y'].includes(mode)?
   (Math.min(...values)+Math.max(...values))/2:Math.min(...values);
  transformSelection(items.map((item,i)=>({...item,[key]:item[key]+target-values[i]})));
 }
}

function rotationForSelection(){
 const items=selectedLayers({movable:true});
 if(!items.length)return;
 if(items.length===1)return studioChange(items[0],{rotation:(items[0].rotation+90)%360});
 const x=items.reduce((sum,item)=>sum+item.x,0)/items.length;
 const y=items.reduce((sum,item)=>sum+item.y,0)/items.length;
 transformSelection(items.map(item=>({...item,x:x-(item.y-y),y:y+(item.x-x),rotation:(item.rotation+90)%360})));
}

function finishMultiTransform(){
 const items=selectedLayers({movable:true});
 if(items.length<2)return;
 const changes=[];
 for(const item of items){
  const node=studioNodes.get(item.id);
  let rotation=(Math.round(node.rotation())%360+360)%360;
  let w=Math.max(1,Math.round(item.w*Math.abs(node.scaleX()))),h=Math.max(1,Math.round(item.h*Math.abs(node.scaleY())));
  let geometry={w,h};
  if(barcodeTypes.has(item.type)){
   if(rotation%90||(!item.compact&&(w<item.w||h<item.h))){
    renderStudio();notice('Use a quarter-turn and keep enough room for each barcode’s modules and quiet zone.',true);return;
   }
   if(item.compact)geometry=codeResize(item,w);
   else if(!linearTypes.has(item.type))geometry={w,h:w};
  }
  changes.push({...item,x:node.x(),y:node.y(),...geometry,rotation});
 }
 transformSelection(changes);
}

function dragSelectedPeers(){
 if(!studioDrag)return;
 const dx=studioDrag.lastPosition.x-studioDrag.item.x,dy=studioDrag.lastPosition.y-studioDrag.item.y;
 for(const item of selectedLayers({movable:true})){
  if(item.id!==studioDrag.item.id)studioNodes.get(item.id)?.position({x:item.x+dx,y:item.y+dy});
 }
}

function finishStudioDrag(group,id){
 const origin=studioDrag?.item;
 const items=selectedLayers({movable:true});
 stopStudioDrag();
 if(!items.some(item=>item.id===id)){
  renderStudio();return notice('Show and unlock the group, or edit an individual layer.',true);
 }
 if(origin&&items.length>1){
  const dx=group.x()-origin.x,dy=group.y()-origin.y;
  transformSelection(items.map(item=>({...item,x:item.x+dx,y:item.y+dy})));
 }else finishStudioTransform(group,id);
}

function drawingCanvas(item){
 const canvas=document.createElement('canvas');canvas.width=item.source_w;canvas.height=item.source_h;
 const context=canvas.getContext('2d');
 for(const stroke of item.strokes){
  context.globalCompositeOperation=stroke.mode==='erase'?'destination-out':'source-over';
  context.fillStyle=context.strokeStyle=stroke.mode==='white'?'white':'black';
  context.lineWidth=stroke.weight;context.lineCap=context.lineJoin='round';
  const [x,y]=stroke.points;
  context.beginPath();context.moveTo(x+.5,y+.5);
  for(let i=2;i<stroke.points.length;i+=2)context.lineTo(stroke.points[i]+.5,stroke.points[i+1]+.5);
  context.stroke();
  if(stroke.points.length===2){context.beginPath();context.arc(x+.5,y+.5,stroke.weight/2,0,Math.PI*2);context.fill()}
 }
 return canvas;
}

function artGesture(stage){
 const tool=()=>$('#studio-tool').value;
 const world=event=>{
  const r=$('#studio-paper').getBoundingClientRect(),scale=studioStage.scaleX();
  return [(event.clientX-r.x)/scale,(event.clientY-r.y)/scale];
 };
 const sourcePoint=(item,point)=>{
  if(!item)return point.map(Math.round);
  const angle=-item.rotation*Math.PI/180,c=Math.cos(angle),s=Math.sin(angle);
  const [x,y]=[point[0]-item.x,point[1]-item.y];
  return [limit(Math.round((x*c-y*s+item.w/2)*item.source_w/item.w),0,item.source_w-1),
          limit(Math.round((x*s+y*c+item.h/2)*item.source_h/item.h),0,item.source_h-1)];
 };
 stage.addEventListener('pointerdown',event=>{
  if(tool()==='select'||event.button!==0||drawingGesture||studioClean)return;
  event.stopImmediatePropagation();event.preventDefault();stage.setPointerCapture(event.pointerId);
  const point=world(event),active=activeObject();
  const item=active?.type==='drawing'&&!active.locked&&!active.hidden?active:null;
  if(tool()==='erase'&&!item)return notice('Select a visible drawing layer to erase.',true);
  const shape=tool()==='marquee'?new Konva.Rect({x:point[0],y:point[1],fill:'#478da62e',stroke:'#00869f',strokeWidth:2}):
   new Konva.Line({points:[...point,...point],stroke:tool()==='white'?'white':tool()==='erase'?'#d59432':'black',
    strokeWidth:limit(Number($('#studio-weight').value)||5,1,48),lineCap:'round',lineJoin:'round'});
  studioGuide.add(shape);
  drawingGesture={pointer:event.pointerId,start:point,item,points:sourcePoint(item,point),shape,tool:tool(),end:point};
 },true);
 stage.addEventListener('pointermove',event=>{
  const g=drawingGesture;if(!g||g.pointer!==event.pointerId)return;
  event.stopImmediatePropagation();
  const point=world(event);g.end=point;
  if(g.tool==='marquee'){
   g.shape.setAttrs({x:Math.min(g.start[0],point[0]),y:Math.min(g.start[1],point[1]),width:Math.abs(point[0]-g.start[0]),height:Math.abs(point[1]-g.start[1])});return;
  }
  const next=sourcePoint(g.item,point);
  if(g.tool==='line'){g.points.splice(2,2,...next);g.shape.points([...g.start,...point]);return}
  if(g.points.length>=10000||next.every((value,i)=>value===g.points.at(i-2)))return;
  g.points.push(...next);g.shape.points([...g.shape.points(),...point]);
 },true);
 const end=(event,cancel)=>{
  const g=drawingGesture;if(!g||g.pointer!==event.pointerId)return;
  event.stopImmediatePropagation();drawingGesture=null;g.shape.destroy();
  if(cancel)return;
  if(g.tool==='marquee'){
   const x=Math.min(g.start[0],g.end[0]),y=Math.min(g.start[1],g.end[1]);
   const right=Math.max(g.start[0],g.end[0]),bottom=Math.max(g.start[1],g.end[1]);
   const items=artwork.objects.filter(item=>{
    const box=boxFor(item);
    return !item.hidden&&box.right>=x&&box.left<=right&&box.bottom>=y&&box.top<=bottom;
   });
   const groups=new Set(items.map(item=>item.group).filter(Boolean));
   setStudioSelection(artwork.objects.filter(item=>items.includes(item)||groups.has(item.group)).map(item=>item.id));
   attachStudioHandles();studioLayers();studioPanel();return;
  }
  const weight=limit(Math.round(Number($('#studio-weight').value)||5),1,48);
  const stroke={mode:g.tool==='line'?'black':g.tool,weight,points:g.points};
  if(g.item){
   const strokes=[...g.item.strokes,stroke];
   if(strokes.length>256||strokes.reduce((n,s)=>n+s.points.length,0)>10000)return notice('This drawing layer is full. Start another layer.',true);
   studioTiles.delete(g.item.id);studioChange(g.item,{strokes});return;
  }
  const xs=g.points.filter((_,i)=>!(i%2)),ys=g.points.filter((_,i)=>i%2);
  const x=Math.min(...xs)-weight,y=Math.min(...ys)-weight,w=Math.max(...xs)-x+weight+1,h=Math.max(...ys)-y+weight+1;
  if(w>4096||h>6000||w*h>1000000)return notice('Drawing area is too large.',true);
  stroke.points=stroke.points.map((value,i)=>value-(i%2?y:x));
  studioNew('drawing',{x:x+w/2,y:y+h/2,w,h,source_w:w,source_h:h,strokes:[stroke],keepPosition:true});
 };
 stage.addEventListener('pointerup',event=>end(event,false),true);
 for(const type of ['pointercancel','lostpointercapture'])stage.addEventListener(type,event=>end(event,true),true);
}

function renderStickers(){
 const grid=$('#sticker-grid');grid.replaceChildren();
 const category=$('#sticker-category').value;
 const assets=category==='Stamps'?stampPresets.map(name=>[name,null]):Object.entries(stickerAssets[category]||{});
 for(const [name,art] of assets){
  const button=document.createElement('button');button.type='button';button.className='secondary';
  const thumb=document.createElement(art?'img':'span');
  thumb.className='asset-thumb';thumb.setAttribute('aria-hidden','true');
  if(art){thumb.alt='';thumb.src='data:image/png;base64,'+art.png;}
  else thumb.textContent=name;
  button.append(thumb,name);
  button.onclick=()=>{
   if(art){
    const scale=Math.min(136/art.w,136/art.h);
    studioNew('sticker',{sticker:name,w:Math.round(art.w*scale),h:Math.round(art.h*scale)});
   }else studioNew('stamp',{text:name,w:Math.min(artwork.width,230),size:20,h:62});
   $('#sticker-library').close();
  };
  grid.append(button);
 }
}

const builtins=[
 ['Warnings','Unauthorized AWOO warning','AWOO DETECTED','Please report all suspicious howling.'],
 ['Certificates','Certified Chaos Engineer','CERTIFIED','Authorized for uncontrolled experimentation.'],
 ['Certificates','Officially Unofficial Certificate','APPROVED','Awarded to: __________________'],
 ['Events','Hacker Permit','PERMIT','Holder: __________________\nValid until: _______________'],
 ['Workshop','Magic Smoke Containment Report','WARNING','Device: __________________\nSmoke contained: Yes / No'],
 ['Workshop','It Was Working Yesterday','OUT OF ORDER','Last known good: _____________'],
 ['Warnings','Error 418: I Am a Thermal Printer','ERROR 418','I am a thermal printer. Feed me paper.'],
 ['Events','Emergency Boop Authorization','BOOP AUTHORIZED','One emergency boop granted.'],
 ['Workshop','Repair Attempt Report','REPAIR REPORT','Item: __________________\nResult: ________________'],
 ['Warnings','Suspicious Wolf Inspection','INSPECTION','Paws inspected: _____________'],
 ['Workshop','Workshop Equipment Label','EQUIPMENT','Name: __________________\nAsset ID: _______________'],
 ['Everyday','Generic traditional receipt','RECEIPT','Item               Amount\n-------------------------\nTotal:'],
 ['Events','Blank event ticket','TICKET','Event: _________________\nDoor: ______ Time: ______'],
 ['Everyday','Contact information card','CONTACT','Name: __________________\nContact: ________________'],
 ['Everyday','Wi-Fi information card','WI-FI','Network: ________________\nPassword: _______________']
];

function builtinReceipt(entry){
 return {title:entry[1],subtitle:'',footer:'',lines:[{type:'heading',text:entry[2]},
  ...entry[3].split('\n').map(text=>({type:'text',text}))]};
}

function renderGallery(){
 const grid=$('#studio-gallery');grid.replaceChildren();
 for(const entry of builtins.filter(item=>item[0]===$('#studio-gallery-category').value)){
  const button=document.createElement('button');button.type='button';button.className='secondary';
  const thumb=document.createElement('span');thumb.className='asset-thumb';thumb.textContent=entry[2].slice(0,4);
  thumb.setAttribute('aria-hidden','true');button.append(thumb,entry[1]);
  button.onclick=()=>{
   const width=artwork.width,design=studioBlank();
   design.title=entry[1];
   const base={type:'text',x:width/2,w:width-12,rotation:0,font:'mono',align:'center'};
   design.objects=[{...base,id:studioId(),type:'stamp',text:entry[2],y:38,h:68,size:Math.min(24,Math.floor((width-26)/Math.max(1,entry[2].length*.62))),bold:true,border:true,weight:2},
    {...base,id:studioId(),text:entry[3],y:172,h:184,size:Math.min(17,Math.floor(width/13)),spacing:23}];
   design.objects.forEach(item=>{item.size=Math.max(9,item.size)});
   loadStudioDesign(design);
  };
  grid.append(button);
 }
}

const drafts={};
let draftDatabase;
const draftMaxBytes=4*1024*1024;

async function validateDraftArtwork(mode,data,checked){
 if(mode!=='studio'&&mode!=='custom')return checked;
 const layers=mode==='studio'?checkedDesign(data).objects:data.lines;
 if(!Array.isArray(layers))throw Error('The saved draft has no layer list.');
 if(new Blob([JSON.stringify(mode==='studio'?{design:data}:data)]).size>draftMaxBytes-1024)
  throw Error('Design exceeds the preview upload limit. Export it as editable JSON.');
 const current=new Map();
 async function dimensions(encoded){
  if(typeof encoded!=='string'||encoded.length<44)throw Error('A saved photo asset is incomplete.');
  let size=current.get(encoded)||checked.get(encoded);
  if(!size){
   const asset=await decodedImage('data:image/png;base64,'+encoded);
   size=asset.width+'x'+asset.height;
  }
  current.set(encoded,size);
  return size;
 }
 for(const layer of layers.filter(item=>item.type==='image')){
  if(mode==='custom'&&!layer.image&&!layer.mask)continue;
  if(!layer.image)throw Error('A photo layer is missing its processed image.');
  const imageSize=await dimensions(layer.image);
  if(layer.mask&&await dimensions(layer.mask)!==imageSize)throw Error('A saved photo and its transparency mask do not match.');
 }
 return current;
}

function openDrafts(){
 if(!draftDatabase)draftDatabase=new Promise((resolve,reject)=>{
  if(!window.indexedDB){reject(Error('Storage is unavailable'));return}
  const request=indexedDB.open('fmi-printpet-drafts',1);
  request.onupgradeneeded=()=>request.result.createObjectStore('drafts');
  request.onsuccess=()=>resolve(request.result);
  request.onerror=()=>reject(request.error);
  request.onblocked=()=>reject(Error('Draft storage is busy'));
 });
 return draftDatabase;
}

async function draftTransaction(key,update){
 const db=await openDrafts();
 return new Promise((resolve,reject)=>{
  const tx=db.transaction('drafts',update?'readwrite':'readonly'),store=tx.objectStore('drafts');
  const get=store.get(key);
  let result;
  get.onsuccess=()=>{
   const current=get.result;
   result=update?update(current):current;
   if(result===null)store.delete(key);
   else if(update&&result&&result!==current)store.put(result,key);
  };
  tx.oncomplete=()=>resolve(result);
  tx.onerror=tx.onabort=()=>reject(tx.error||Error('Draft storage is unavailable'));
 });
}

function displayDraft(state,message){
 state.label.textContent=message;
 state.restore.hidden=state.discard.hidden=!state.pending;
}

function draftSnapshot(mode){
 if(mode==='studio')return artwork;
 if(mode==='custom'){
  const data=customData();delete data.copies;return data;
 }
 const data=Object.fromEntries(new FormData($('#'+mode)));
 delete data.copies;delete data.print_pass;delete data.challenge_code;
 return data;
}

async function writeDraft(state){
 if(!state.ready||state.pending||!state.dirty||state.writing)return;
 state.writing=true;state.dirty=false;
 try{
  const data=draftSnapshot(state.mode);
  const checked=await validateDraftArtwork(state.mode,data,state.checked);
  state.checked=checked;
  const at=Date.now(),revision=state.revision,key=studioId();
  const result=await draftTransaction(state.mode,current=>
   (current?.revision??null)===revision?{data,at,revision:key}:current);
  if(result?.revision!==key){
   state.pending=result;state.revision=result?.revision??null;
   displayDraft(state,'Another tab changed this local draft. Restore or discard it before autosave resumes.');return;
  }
  state.revision=key;
  // An edit made during this write is still waiting for its own save.
  if(!state.dirty)displayDraft(state,'Draft saved on this browser.');
 }catch(error){displayDraft(state,error.name==='QuotaExceededError'?'Draft storage is full. Export your design.':error.message||'Draft storage unavailable.')}
 finally{state.writing=false;if(state.dirty&&!state.pending)scheduleDraft(state.mode)}
}

function scheduleDraft(mode){
 const state=drafts[mode];
 if(!state||state.restoring)return;
 clearTimeout(state.timer);state.dirty=true;
 if(state.ready&&!state.pending){
  displayDraft(state,'Saving draft…');
  state.timer=setTimeout(()=>writeDraft(state),450);
 }
}

function beginDraft(panel){
 const mode=panel.dataset.draftTools,state=drafts[mode]={mode,ready:false,pending:null,dirty:false,revision:null,checked:new Map()};
 panel.innerHTML='<p class="small">Drafts are stored in this browser.</p><div class="controls"><button type="button" class="secondary" data-restore hidden>Restore draft</button><button type="button" class="secondary" data-discard hidden>Discard draft</button><button type="button" class="secondary" data-new>Start new design</button></div>';
 state.label=panel.querySelector('p');state.restore=panel.querySelector('[data-restore]');state.discard=panel.querySelector('[data-discard]');
 draftTransaction(mode).then(record=>{
  state.pending=record;state.revision=record?.revision??null;state.ready=true;
  if(record){displayDraft(state,'A recoverable draft is saved in this browser.');if(panel.closest('details'))panel.closest('details').open=true}
  else if(state.dirty)scheduleDraft(mode);
 }).catch(()=>displayDraft(state,'Draft storage unavailable. Export your design to keep it.'));
 state.restore.onclick=async()=>{
  if(!state.pending||state.restoring)return;
  const data=state.pending.data;
  state.restoring=true;state.restore.disabled=true;state.discard.disabled=true;
  displayDraft(state,'Checking saved artwork…');
  try{
   const checked=await validateDraftArtwork(mode,data,state.checked);
   if(mode==='studio'){
    const design=checkedDesign(data);
    let preview=null;
    if(design.objects.length){
     const raster=await api('/api/studio/preview','POST',{design,verify_assets:true});
     preview={data:raster,image:await decodedImage('data:image/png;base64,'+raster.image)};
    }
    loadStudioDesign(design,preview);
   }else if(mode==='custom')setCustom(data);
   else{
    const form=$('#'+mode);
    for(const [key,value] of Object.entries(data))if(form.elements[key]&&typeof value==='string')form.elements[key].value=value;
    if(mode==='fine')drawFine();else drawCustomFine();
   }
   state.checked=checked;
   state.pending=null;state.dirty=false;displayDraft(state,'Draft restored from this browser.');
  }catch(error){displayDraft(state,'Saved draft kept. '+error.message)}
  finally{state.restoring=false;state.restore.disabled=false;state.discard.disabled=false}
 };
 async function discard(startNew){
  if(state.restoring||!state.ready&&state.pending)return;
  clearTimeout(state.timer);state.restoring=true;
  try{
   if(state.ready){
    if(state.writing)return displayDraft(state,'Draft is being saved. Try again shortly.');
    const removed=await draftTransaction(mode,current=>(current?.revision??null)===state.revision?null:current);
    if(removed){state.pending=removed;state.revision=removed.revision;return displayDraft(state,'A newer draft is available to restore.')}
   }
   state.pending=null;state.revision=null;state.dirty=false;state.checked.clear();
   if(startNew){
    if(mode==='studio')loadStudioDesign(studioBlank());
    else if(mode==='custom')setCustom({title:'',lines:[]});
    else $('#'+mode).reset();
   }
   displayDraft(state,'Draft storage is local to this browser.');
  }catch(error){displayDraft(state,error.message)}
  finally{state.restoring=false}
 }
 state.discard.onclick=()=>{if(confirm('Discard the saved draft?'))discard(false)};
 panel.querySelector('[data-new]').onclick=()=>{if(confirm('Start a new design and discard the saved draft?'))discard(true)};
 if(mode!=='studio')for(const event of ['input','reset'])$('#'+mode).addEventListener(event,()=>scheduleDraft(mode));
}

async function shareDesign(payload,name){
 const file=new File([JSON.stringify(payload,null,2)],name,{type:'application/json'});
 if(navigator.canShare?.({files:[file]})&&navigator.share){
  try{await navigator.share({files:[file],title:'Print Pet design'});return}
  catch(error){if(error.name==='AbortError')return}
 }
 downloadReceiptJson(payload,name);
}

async function exportStudioPng(){
 if(!artwork.objects.length)return notice('Add something to the paper first.',true);
 const button=$('#studio-png');button.disabled=true;
 try{
  const version=studioEpoch;
  if(previewAt!==version&&!studioRequest)void previewStudio(version);
  const until=performance.now()+12000;
  while(previewAt!==version&&performance.now()<until&&studioEpoch===version){
   if(!studioRequest&&!$('#studio-render').textContent.startsWith('Updating'))break;
   await new Promise(resolve=>setTimeout(resolve,50));
  }
  if(version!==studioEpoch||previewAt!==version)throw Error('Wait for the current thermal preview to finish.');
  const img=$('#studio-thermal');await img.decode();
  if(version!==studioEpoch)throw Error('Artwork changed during export. Try again.');
  const link=document.createElement('a');
  link.download='print-pet-thermal.png';
  link.href=img.src;
  if($('#studio-png-margin').checked){
   const canvas=document.createElement('canvas');canvas.width=Number(settings.print_area_dots);canvas.height=img.naturalHeight;
   const context=canvas.getContext('2d');context.fillStyle='white';context.fillRect(0,0,canvas.width,canvas.height);
   context.imageSmoothingEnabled=false;context.drawImage(img,Number(settings.print_margin_left),0);
   link.href=canvas.toDataURL('image/png');
  }
  link.click();
 }catch(error){notice(error.message,true)}
 finally{button.disabled=false}
}

function estimatePaper(dots,copies=1){
 const artwork=paperMm(dots);
 const total=artwork+paperAllowance.feed_mm+paperAllowance.cutter_mm;
 return 'Artwork '+artwork+' mm · Feed '+paperAllowance.feed_mm+' mm'+
  (paperAllowance.cutter_mm?' · Cutter '+paperAllowance.cutter_mm+' mm':'')+
  ' · Estimated '+total+' mm per copy'+(copies>1?' · '+(total*copies)+' mm for '+copies+' copies':'');
}

function confirmedCopies(input,dots){
 if(!input)return 1;
 if(!input.reportValidity())return 0;
 const copies=Number(input.value);
 return copies<2||confirm(estimatePaper(dots,copies)+'\n\nQueue '+copies+' physical copies?')?copies:0;
}

function receiptEstimatedDots(){
 return customData().lines.reduce((sum,item,index)=>{
  const row=$('#lines').children[index],photo=row?.querySelector('.item-preview');
  const extra=item.type==='image'?photo?.naturalHeight||0:item.type==='columns'?38:
   ['frame','vertical','line','separator'].includes(item.type)?item.height||20:
    barcodeTypes.has(item.type)?row?.paperBlock?.querySelector('img')?.naturalHeight||116:30*(item.size||1);
  return sum+extra+2*(item.padding||0);
 },360);
}

function refreshPlayground(status){
 if(status.paper_allowance)paperAllowance=status.paper_allowance;
 for(const input of $all('.print-copies'))input.max=status.admin_print?'10':'3';
 if(typeof artwork!=='undefined'&&artwork)paperStatus(studioLength());
 const counts=status.counts||{};
 $('#station-counts').textContent='Station software totals · '+(counts.successful||0)+' successful prints · '+
  (counts.memes||0)+' memes · '+(counts.receipts||0)+' receipts · '+(counts.awoo||0)+' AWOO fines · '+
  (counts.estimated_paper_mm||0)+' mm estimated paper · '+(status.queue||0)+' queued';
 const pet=$('#station-pet');
 pet.hidden=status.pet_personality===false;
 pet.textContent=status.pet_message||'';
 pet.classList.toggle('pet-idle',status.pet_state==='idle');
}

async function calibrationOptions(){
 const chart=$('#cal-chart').value;
 if(chart==='qr')return {};
 if(chart==='barcode'){
  const modules=$('#cal-modules').value.split(',').map(value=>Number(value.trim()));
  if(modules.some(value=>!Number.isInteger(value)||value<2||value>8))throw Error('Enter module sizes between 2 and 8 dots.');
  return {chart,format:$('#cal-format').value,payload:$('#cal-payload').value,modules,ecc:$('#cal-ecc').value,aztec_ecc:Number($('#cal-aztec-ecc').value)};
 }
 const file=$('#cal-image').files[0];
 if(chart!=='image'||!file)return {chart};
 if(file.size>2*1024*1024)throw Error('Calibration image limit is 2 MiB.');
 const reader=new FileReader();
 const image=await new Promise((resolve,reject)=>{
  reader.onload=()=>resolve(reader.result.split(',')[1]);reader.onerror=()=>reject(reader.error);
  reader.readAsDataURL(file);
 });
 return {chart,image};
}

function selectAllStudio(){
 setStudioSelection(artwork.objects.map(item=>item.id));attachStudioHandles();studioLayers();studioPanel();
}

function nudgeStudio(dx,dy){
 const items=selectedLayers({movable:true});
 if(items.length===1)return studioChange(items[0],{x:items[0].x+dx,y:items[0].y+dy},false);
 if(items.length>1)transformSelection(items.map(item=>({...item,x:item.x+dx,y:item.y+dy})));
}

function initPlayground(){
 for(const panel of $all('[data-draft-tools]'))beginDraft(panel);
 new MutationObserver(()=>scheduleDraft('custom')).observe($('#lines'),{childList:true});
 const flushDrafts=()=>{for(const state of Object.values(drafts))void writeDraft(state)};
 window.addEventListener('pagehide',flushDrafts);
 document.addEventListener('visibilitychange',()=>{if(document.hidden)flushDrafts()});
 $('#studio-tool').onchange=()=>{
  const tool=$('#studio-tool').value;
  $('#studio-brush-size').hidden=!fieldTools.has(tool);
  $('#studio-stage').style.cursor=tool==='select'?'':'crosshair';
  for(const item of artwork.objects)studioNodes.get(item.id)?.draggable(!item.locked&&tool==='select');
 };
 artGesture($('#studio-stage'));
 $('#studio-select-all').onclick=selectAllStudio;
 $('#studio-deselect').onclick=()=>selectStudio(null);
 $('#studio-multi').onchange=()=>studioLayers();
 $('#studio-exit-select').onclick=()=>{$('#studio-multi').checked=false;selectStudio(null)};
 $('#studio-group').onclick=()=>groupStudio();
 $('#studio-ungroup').onclick=()=>groupStudio(true);
 $('#studio-member').onclick=()=>{if(selected)selectStudio(selected,false,true)};
 for(const [control,prop] of [['#studio-lock','locked'],['#studio-hide','hidden']])$(control).onclick=()=>{
  const items=selectedLayers();if(items.length)replaceSelectedLayers(items.map(item=>({...item,[prop]:!items.every(layer=>layer[prop])})));
 };
 $('#studio-arrange').onchange=event=>{if(event.target.value)arrangeStudio(event.target.value);event.target.value=''};
 const focus=$('#studio-focus'),page=$('#page-studio'),panel=$('#studio-focus-panel');
 let focusedScroll=null;
 panel.onclick=()=>{
  const open=page.classList.toggle('studio-panel-open');
  panel.setAttribute('aria-expanded',open);
 };
 const changeFocus=enabled=>{
  if(enabled){
   focusedScroll=window.scrollY;
   studioOptions.focusBase=studioStage.scaleX()/studioOptions.zoom;
  }
  page.classList.remove('studio-panel-open');panel.setAttribute('aria-expanded','false');
  page.classList.toggle('studio-focus',enabled);panel.hidden=!enabled;
  focus.textContent=enabled?'Exit fullscreen':'Fullscreen';focus.setAttribute('aria-pressed',enabled);
  if(!enabled){
   const holdScale=studioOptions.focusBase;
   requestAnimationFrame(()=>{
    if(!page.classList.contains('studio-focus')&&studioOptions.focusBase===holdScale){
     sizeStudio();window.scrollTo(0,focusedScroll);
    }
   });
  }
 };
 let lastTouchFocus=-Infinity;
 focus.addEventListener('pointerup',event=>{
  if(event.pointerType!=='touch')return;
  event.preventDefault();lastTouchFocus=performance.now();
  changeFocus(!page.classList.contains('studio-focus'));
 });
 focus.onclick=event=>{
  if(event.pointerType==='touch'&&performance.now()-lastTouchFocus<750)return;
  changeFocus(!page.classList.contains('studio-focus'));
 };
 document.addEventListener('keydown',event=>{
  if(event.key==='Escape'&&page.classList.contains('studio-focus'))changeFocus(false);
 });
 $('#studio-stickers').onclick=async()=>{
  try{
   if(!Object.keys(stickerAssets).length)stickerAssets=await api('/assets/stickers.json');
   $('#sticker-category').replaceChildren(...[...Object.keys(stickerAssets),'Stamps'].map(name=>new Option(name,name)));
   renderStickers();$('#sticker-library').showModal();
  }catch(error){notice(error.message,true)}
 };
 $('#sticker-close').onclick=()=>$('#sticker-library').close();
 $('#sticker-category').onchange=renderStickers;
 $('#studio-gallery-category').replaceChildren(...[...new Set(builtins.map(entry=>entry[0]))].map(name=>new Option(name,name)));
 $('#studio-gallery-category').onchange=renderGallery;renderGallery();
 $('#receipt-builtins').replaceChildren(...builtins.map((entry,i)=>new Option(entry[1],String(i))));
 $('#receipt-builtin-load').onclick=()=>setCustom(builtinReceipt(builtins[Number($('#receipt-builtins').value)]));
 $('#studio-share').onclick=()=>shareDesign({format:'fmi-meme-studio-v1',design:artwork},'print-pet-meme.json');
 $('#share-receipt').onclick=()=>shareDesign({format:'fmi-receipt-template-v1',receipt:customData()},'fmi-receipt-template.json');
 $('#studio-png').onclick=exportStudioPng;
 $('#studio-copies').oninput=()=>paperStatus(studioLength());
 const calFields=()=>{
  const chart=$('#cal-chart').value,format=$('#cal-format').value;
  $('#cal-barcode').hidden=chart!=='barcode';$('#cal-image-field').hidden=chart!=='image';
  $('#cal-barcode-note').hidden=chart!=='barcode';
  $('#cal-barcode-note').textContent=format==='datamatrix'?'Dense DataMatrix symbols may be difficult to scan on thermal paper. Consider using a QR code for better general smartphone compatibility.':
   (['code128','ean13'].includes(format)?'Start with 3 dots per module for a physical scan.':'Start with 4 dots per module for a physical scan.');
  $('#cal-qr-ecc').hidden=format!=='qr';$('#cal-aztec-field').hidden=format!=='aztec';$('#cal-payload').disabled=format==='ean13';
  $('#qr-calibration').textContent=chart==='qr'?'Print QR calibration':'Print calibration chart';
 };
 $('#cal-chart').onchange=calFields;
 $('#cal-format').onchange=()=>{$('#cal-modules').value=$('#cal-format').value==='ean13'?'2, 3, 4':'2, 3, 4, 5, 6';calFields()};
 calFields();
}
