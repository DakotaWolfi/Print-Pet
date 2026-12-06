'use strict';

const studioTypes={text:'Text',stamp:'Warning stamp',image:'Photo',qr:'QR Code',code128:'Code 128',ean13:'EAN-13',
 datamatrix:'DataMatrix',aztec:'Aztec',frame:'Frame',rectangle:'Rectangle',ellipse:'Ellipse',
 line:'Horizontal line',vertical:'Vertical line',separator:'Separator'};
const studioLimits={max_height_dots:12000,max_layer_width:4096,max_layer_height:6000,
 max_layer_pixels:3000000,workspace_overhang:4096,dpi:180};
const studioStartingPaper=240;
const studioExtensionMm=100;
const studioMaxObjects=82;
const studioFonts={sans:'Sans serif',mono:'Monospace',serif:'Serif'};
const studioOptions={prevent:false,snap:false,guides:false,zoom:1};
let artwork,studioStage,studioLayer,studioGuide,studioTransformer,selected=null;
let studioUndo=[],studioRedo=[],studioNodes=new Map(),studioTiles=new Map(),studioSources=new Map();
let studioWarnings={},studioCapacities={},studioRenderTimer,studioEpoch=0,studioRequest=false,studioClean=false;
let previewAt=-1;
let insertingPhoto=false;
let studioPress,studioDrag,studioEdgeFrame=0;
let studioView,studioEditScroll;

function studioId(){
 const bits=new Uint32Array(2);crypto.getRandomValues(bits);
 return 'o-'+bits[0].toString(36)+'-'+bits[1].toString(36);
}
function studioBlank(){return {version:1,width:printableWidth(),title:'Meme Studio',length:0,automaticLength:true,objects:[]}}
function activeObject(){return artwork.objects.find(item=>item.id===selected)}
function boxFor(item){
 const a=item.rotation*Math.PI/180, w=(Math.abs(Math.cos(a))*item.w+Math.abs(Math.sin(a))*item.h)/2;
 const h=(Math.abs(Math.sin(a))*item.w+Math.abs(Math.cos(a))*item.h)/2;
 return {w,h,left:item.x-w,right:item.x+w,top:item.y-h,bottom:item.y+h};
}
function studioContentLength(items=artwork.objects){
 const boxes=items.map(boxFor).filter(box=>Math.floor(box.left+.501)<artwork.width&&Math.ceil(box.right-.501)>0);
 return Math.min(studioLimits.max_height_dots,Math.max(0,...boxes.map(box=>Math.ceil(box.bottom-.501))));
}
function studioLength(){
 return artwork.automaticLength?Math.max(artwork.length,studioContentLength(),artwork.objects.length?1:0):artwork.length;
}
function paperMm(dots){return Math.round(dots*25.4/studioLimits.dpi)}
function paperDots(mm){return Math.round(mm*studioLimits.dpi/25.4)}
function collisions(item){
 const b=boxFor(item);
 return artwork.objects.filter(other=>other.id!==item.id).reduce((area,other)=>{
  const a=boxFor(other);
  return area+Math.max(0,Math.min(a.right,b.right)-Math.max(a.left,b.left))*
    Math.max(0,Math.min(a.bottom,b.bottom)-Math.max(a.top,b.top));
 },0);
}
function studioGeometryLimits(){
 const overhang=studioLimits.workspace_overhang;
 return [['x',-overhang,512+overhang],['y',-overhang,studioLimits.max_height_dots+overhang],
  ['w',1,studioLimits.max_layer_width],['h',1,studioLimits.max_layer_height],['rotation',0,359]];
}
function layerPixels(exclude){
 return artwork.objects.reduce((sum,item)=>sum+(item.id===exclude?0:item.w*item.h),0);
}
function place(item,old=null,snap=false){
 const x=snap?Math.round(item.x/8)*8:item.x, y=snap?Math.round(item.y/8)*8:item.y;
 const candidate={...item,x:Math.round(x*100)/100,y:Math.round(y*100)/100};
 for(const [key,min,max] of studioGeometryLimits()){
  if(!Number.isFinite(candidate[key])||candidate[key]<min||candidate[key]>max)return null;
 }
 if(layerPixels(candidate.id)+candidate.w*candidate.h>studioLimits.max_layer_pixels)return null;
 const moved=!old||['x','y','w','h','rotation'].some(key=>Math.abs(candidate[key]-old[key])>.001);
 if(moved&&studioOptions.prevent&&collisions(candidate)>=Math.max(.001,old?collisions(old):0))return null;
 return candidate;
}
function preserveHistory(stack,snapshot){
 stack.push(snapshot);
 let total=0;
 for(let i=stack.length-1;i>=0;i--){
  total+=stack[i].objects.reduce((n,item)=>n+200+(item.image?.length||0)+(item.mask?.length||0),0);
  if(total>12*1024*1024||stack.length-i>32){stack.splice(0,i+1);break}
 }
}
function retainStudioAssets(){
 const images=new Set([artwork,...studioUndo,...studioRedo].flatMap(doc=>doc.objects.filter(item=>item.image).map(studioPhotoKey)));
 for(const image of studioSources.keys())if(!images.has(image))studioSources.delete(image);
 // Keep recent originals for revisiting image edits, with the printable PNG
 // as the fallback when the browser's source-photo budget is reached.
 const blobs=new Set();let bytes=0;
 for(const [image,asset] of [...studioSources].reverse()){
  if(!blobs.has(asset.source)){blobs.add(asset.source);bytes+=asset.source.size}
  if(bytes>32*1024*1024)studioSources.delete(image);
 }
 for(const id of studioTiles.keys())if(!artwork.objects.some(item=>item.id===id))studioTiles.delete(id);
}
function studioPhotoKey(item){return item.image+':'+(item.mask||'')+':'+(item.white_tolerance??'')+':'+(item.remove_white??'')}
function commitStudio(next, nextSelected=selected, {panel=true,remember=true}={}){
 if(remember){
  preserveHistory(studioUndo,artwork);
  studioRedo=[];
 }
 artwork=next;selected=nextSelected;
 retainStudioAssets();
 renderStudio(panel);
 scheduleStudio();
}
function studioChange(item, patch, panel=true){
 const next={...item,...patch};
 if(JSON.stringify(item)===JSON.stringify(next))return;
 const positioned=place(next,item);
 if(!positioned){notice('This change exceeds the workspace or layer size limit, or overlaps another layer.',true);renderStudio(true);return}
 commitStudio({...artwork,objects:artwork.objects.map(obj=>obj.id===item.id?positioned:obj)},item.id,{panel});
}
function useStudioHistory(from,to){
 if(!from.length)return;
 preserveHistory(to,artwork);
 commitStudio(from.pop(),selected,{remember:false});
}
function removeStudio(){
 if(!activeObject())return;
 commitStudio({...artwork,objects:artwork.objects.filter(item=>item.id!==selected)},null);
}
function studioNew(kind,patch={}){
 if(artwork.objects.length>=studioMaxObjects)return notice('This design has reached the layer limit.',true);
 if(studioClean)toggleStudioPreview();
 const docWidth=artwork.width;
 const isCode=barcodeTypes.has(kind);
 const w=Math.min(docWidth, isCode?(linearTypes.has(kind)?270:120):kind==='stamp'?Math.min(180,docWidth*.9):196);
 const h=isCode?(linearTypes.has(kind)?84:w):kind==='text'?70:kind==='stamp'?58:kind==='line'||kind==='separator'?14:90;
 let item={id:studioId(),type:kind,x:docWidth/2,y:Math.max(50,studioLength()/2),w,h,rotation:kind==='stamp'?350:0,...patch};
 if(isCode)Object.assign(item,{text:kind==='ean13'?'':kind==='qr'?'':(patch.text||''),module:2,ecc:'M',aztec_ecc:23,hri:false,...patch});
 else if(kind==='text'||kind==='stamp')Object.assign(item,{text:kind==='stamp'?'WARNING':'Your text',size:kind==='stamp'?Math.min(25,Math.floor(w/6)):28,
  font:'sans',align:kind==='stamp'?'center':'left',bold:kind==='stamp',underline:false,inverse:false,opaque:false,...patch});
 else if(shapeTypes.has(kind)||kind==='rectangle'||kind==='ellipse')Object.assign(item,{weight:3,filled:false,opaque:false,...patch});
 if(kind==='vertical')item.w=12;
 if(!artwork.objects.length)item.y=boxFor(item).h+10;
 if(studioOptions.prevent)item.y=studioLength()+boxFor(item).h+6;
 const placed=place(item);
 if(!placed)return notice('There is no room for this layer within the workspace and layer size limits.',true);
 commitStudio({...artwork,objects:[...artwork.objects,placed]},item.id);
 return placed;
}

function studioLabel(item){
 const text=item.text?.trim().split('\n')[0];
 return studioTypes[item.type]+(text?' · '+text:'');
}
const textMetrics=document.createElement('canvas').getContext('2d');
function minimumTextHeight(item,text){
 const inset=item.type==='stamp'?7:1;
 const family={sans:'"DejaVu Sans",sans-serif',mono:'"DejaVu Sans Mono",monospace',
  serif:'"DejaVu Serif",serif'}[item.font]||'sans-serif';
 textMetrics.font=(item.bold?'bold ':'')+item.size+'px '+family;
 const width=Math.max(1,item.w-2*inset-2);
 let lines=0;
 for(const paragraph of text.split('\n')){
  let line='';
  for(const word of paragraph.match(/\S+|\s+/g)||[]){
   if(line&&textMetrics.measureText(line+word.trimEnd()).width>width){lines++;line=''}
   if(textMetrics.measureText(word).width>width){
    for(const character of word){
     if(line&&textMetrics.measureText(line+character).width>width){lines++;line=''}
     line+=character;
    }
   }else line+=line?word:word.trimStart();
  }
  lines++;
 }
 return Math.min(studioLimits.max_layer_height,lines*Math.max(item.spacing||0,Math.ceil(item.size*1.24))+inset*2);
}
function studioTextChange(item,text){
 const patch={text};
 if(item.type==='text'||item.type==='stamp')patch.h=Math.max(item.h,minimumTextHeight(item,text));
 studioChange(item,patch,false);
}
function studioPanel(){
 const item=activeObject(), properties=$('#studio-properties');
 $('#studio-context').hidden=!item;
 $('#studio-layer-actions').hidden=!item;
 if(!item){properties.replaceChildren();return}
 $('#studio-object-label').textContent=studioTypes[item.type];
 properties.replaceChildren();
 const fields=document.createElement('div');fields.className='field-grid';properties.append(fields);
 const field=(label,key,opts={})=>{
  const wrapper=document.createElement('label');wrapper.textContent=label;
  const input=document.createElement(opts.choices?'select':opts.type==='textarea'?'textarea':'input');
  input.dataset.property=key;
  if(opts.choices)for(const [value,name] of Object.entries(opts.choices))input.add(new Option(name,value));
  else if(opts.type&&opts.type!=='textarea')input.type=opts.type;
  if(opts.min!==undefined)input.min=opts.min;
  if(opts.max!==undefined)input.max=opts.max;
  if(opts.step!==undefined)input.step=opts.step;
  if(opts.length!==undefined)input.maxLength=opts.length;
  if(opts.type==='checkbox'){input.checked=Boolean(item[key]);wrapper.classList.add('check')}
  else input.value=item[key]??opts.default??'';
  const isNumeric=opts.type==='number'||opts.number;
  input.addEventListener('change',()=>{
   if(!input.checkValidity()){input.reportValidity();return}
   const value=opts.type==='checkbox'?input.checked:isNumeric?Number(input.value):input.value;
   const current=activeObject();
   if(!current)return;
   if(key==='text'){clearTimeout(input.commitTimer);studioTextChange(current,value);return}
   const patch={[key]:value};
   if(barcodeTypes.has(current.type)&&!linearTypes.has(current.type)&&(key==='h'||key==='w'))Object.assign(patch,{h:value,w:value});
   studioChange(current,patch,false);
   if(key==='h'||key==='w'){
    for(const dim of ['h','w']){const entry=properties.querySelector('[data-property='+dim+']');if(entry)entry.value=activeObject()?.[dim]}
   }
  });
  if(key==='text')input.addEventListener('input',()=>{
   clearTimeout(input.commitTimer);
   const active=activeObject();
   if(!active)return;
   if(barcodeTypes.has(active.type))studioBarcodeStatus({...active,text:input.value});
   input.commitTimer=setTimeout(()=>{
    const current=activeObject();
    if(current?.id===active.id)studioTextChange(current,input.value);
   },260);
  });
  wrapper.append(input);(opts.full?properties:fields).append(wrapper);if(opts.full)properties.append(fields);
  return input;
 };
 if(item.type==='image'){
  const edit=document.createElement('button');edit.type='button';edit.textContent='Edit image';edit.className='secondary';
  edit.onclick=()=>editStudioPhoto(null,item.id);
  properties.append(edit);
  field('Keep transparent regions','transparent',{type:'checkbox'});
 }else if(barcodeTypes.has(item.type)){
  field('Code content','text',{type:'textarea',length:{qr:2953,aztec:1914,datamatrix:1558,ean13:30,code128:253}[item.type],full:true});
  const info=document.createElement('p');info.className='barcode-feedback';info.id='studio-code-feedback';properties.insertBefore(info,fields);
  field('Module size','module',{type:'number',min:1,max:8});
  if(item.type==='qr')field('Error correction','ecc',{choices:{L:'L · Low',M:'M · Medium',Q:'Q · Quartile',H:'H · High'}});
  if(item.type==='aztec')field('Error correction (%)','aztec_ecc',{type:'number',min:5,max:95});
  if(linearTypes.has(item.type))field('Show code text','hri',{type:'checkbox'});
  studioBarcodeStatus(item);
 }else if(item.type==='text'||item.type==='stamp'){
  field('Text','text',{type:'textarea',length:512,full:true});
  field('Size in dots','size',{type:'number',min:9,max:96});
  field('Font','font',{choices:studioFonts});
  field('Alignment','align',{choices:{left:'Left',center:'Center',right:'Right'}});
  for(const [label,key] of [['Bold','bold'],['Underline','underline'],['White on black','inverse'],['Opaque background','opaque']])field(label,key,{type:'checkbox'});
 }else{
  field('Stroke','weight',{type:'number',min:1,max:18});
  if(['rectangle','frame','ellipse'].includes(item.type))field('Filled','filled',{type:'checkbox'});
  field('White background','opaque',{type:'checkbox'});
 }
 const detail=document.createElement('details');const summary=document.createElement('summary');
 summary.textContent='Exact position, size and rotation';detail.append(summary);properties.append(detail);
 const dimensions=document.createElement('div');dimensions.className='field-grid';detail.append(dimensions);
 const labels={x:'Horizontal center (dots)',y:'Vertical center (dots)',w:'Width in dots',h:'Height in dots',rotation:'Rotation in degrees'};
 for(const [key,min,max] of studioGeometryLimits()){
  const step=key==='x'||key==='y'?.01:key==='rotation'&&barcodeTypes.has(item.type)?90:1;
  const control=field(labels[key],key,{type:'number',min,max,step});
  dimensions.append(control.parentNode);
 }
 studioObjectWarning();
}

function studioBarcodeStatus(item){
 const node=$('#studio-code-feedback');
 if(!node)return;
 const bytes=new TextEncoder().encode(item.text||'').length;
 const capacity=studioCapacities[item.id];
 const over=item.type==='qr'&&Number.isInteger(capacity)&&bytes>capacity;
 const problem=basicBarcodeMessage(item);
 const count=(item.text||'').length+' characters · '+bytes+' bytes';
 node.textContent=problem||(over?count+' · '+(bytes-capacity)+' bytes over':
  count+(item.type==='qr'&&Number.isInteger(capacity)?' · '+Math.max(0,capacity-bytes)+' bytes left':''));
 node.classList.toggle('error',Boolean(problem||over));
}
function studioObjectWarning(){
 const warning=$('#studio-object-warning');
 warning.textContent=studioWarnings[selected]||'';
 const item=activeObject();
 if(item&&barcodeTypes.has(item.type))studioBarcodeStatus(item);
}
function selectStudio(id){
 selected=id;
 attachStudioHandles();
 studioLayers();
 studioPanel();
}
function studioLayers(){
 const list=$('#studio-layers');list.replaceChildren();
 for(const item of [...artwork.objects].reverse()){
  const li=document.createElement('li'),button=document.createElement('button');
  button.type='button';button.textContent=studioLabel(item);
  button.setAttribute('aria-pressed',item.id===selected);
  const box=boxFor(item),outside=box.right<=0||box.left>=artwork.width||box.bottom<=0||box.top>=studioLength();
  button.toggleAttribute('data-off-paper',outside);
  button.title=button.textContent+(outside?' · Off paper':'');
  button.onclick=()=>{selectStudio(item.id);scrollToObject(item)};
  li.append(button);list.append(li);
 }
 $('#studio-layer-actions').hidden=!activeObject();
}
function scrollToObject(item){
 if(studioClean)toggleStudioPreview();
 const viewport=$('#studio-scroll');
 const paper=$('#studio-paper').getBoundingClientRect(),view=viewport.getBoundingClientRect(),scale=studioStage.scaleY();
 const x=paper.left-view.left+item.x*scale,y=paper.top-view.top+item.y*scale;
 if(x<25||x>viewport.clientWidth-25)viewport.scrollLeft+=x-viewport.clientWidth/2;
 if(y<25||y>viewport.clientHeight-25)viewport.scrollTop+=y-viewport.clientHeight/2;
 scrollStudioCanvas();
}
function studioReorder(direction){
 const items=[...artwork.objects],index=items.findIndex(item=>item.id===selected);
 if(index<0)return;
 const to={front:items.length-1,back:0,up:Math.min(items.length-1,index+1),down:Math.max(0,index-1)}[direction];
 if(to===undefined||to===index)return;
 items.splice(to,0,items.splice(index,1)[0]);commitStudio({...artwork,objects:items});
}
function duplicateStudio(){
 const item=activeObject();
 if(!item||artwork.objects.length>=studioMaxObjects)return;
 const copy={...item,id:studioId(),x:item.x+14,y:item.y+18};
 if(studioOptions.prevent)copy.y=studioLength()+boxFor(copy).h+6;
 const placed=place(copy);
 if(!placed)return notice('There is no room to duplicate this layer.',true);
 commitStudio({...artwork,objects:[...artwork.objects,placed]},copy.id);
 scrollToObject(placed);
}

function studioNode(item){
 const group=new Konva.Group({x:item.x,y:item.y,id:item.id,rotation:item.rotation,draggable:true});
 const w=item.w,h=item.h,x=-w/2,y=-h/2;
 // A transparent hit rectangle keeps empty parts of frames and transparent photos selectable.
 group.add(new Konva.Rect({x,y,width:w,height:h,fill:'rgba(0,0,0,0.001)'}));
 const tile=studioTiles.get(item.id);
 if(tile)group.add(new Konva.Image({x,y,width:w,height:h,image:tile,listening:false}));
 else if(item.type==='image'&&item.image){
  const visual=new Konva.Image({x,y,width:w,height:h,listening:false});
  if(item.mask&&!item.transparent)group.add(new Konva.Rect({x,y,width:w,height:h,fill:'white',listening:false}));
  const preview=studioSources.get(studioPhotoKey(item))?.preview;
  if(item.mask&&!preview){
   photoCanvas(item).then(canvas=>{if(visual.getLayer())visual.image(canvas)}).catch(()=>{});
  }else{
   const image=new Image();
   image.onload=()=>{if(visual.getLayer())visual.image(image)};
   image.src='data:image/png;base64,'+(preview||item.image);
  }
  group.add(visual);
 }else if(item.type==='text'||item.type==='stamp'||barcodeTypes.has(item.type)){
  const bar=barcodeTypes.has(item.type);
  if(bar||item.opaque||item.inverse||item.type==='stamp')group.add(new Konva.Rect({x,y,width:w,height:h,
   fill:item.inverse?'black':'white',stroke:item.type==='stamp'||bar?'#35262a':undefined,strokeWidth:item.type==='stamp'?3:1,listening:false}));
  group.add(new Konva.Text({x:x+3,y:y+3,width:Math.max(1,w-6),height:Math.max(1,h-6),
   text:bar?(item.text?studioTypes[item.type]+'…':'Enter '+studioTypes[item.type]+' content'):item.text,
   fontFamily:bar?'sans-serif':{'sans':'DejaVu Sans','mono':'monospace','serif':'serif'}[item.font],
   fontSize:bar?14:item.size,fontStyle:item.bold?'bold':'normal',align:item.align||'left',fill:item.inverse?'white':'black',listening:false}));
 }else if(item.type==='ellipse'){
  group.add(new Konva.Ellipse({radiusX:w/2,radiusY:h/2,stroke:'black',strokeWidth:item.weight,fill:item.filled?'black':undefined,listening:false}));
 }else{
  group.add(new Konva.Rect({x,y,width:w,height:h,stroke:'black',strokeWidth:item.weight,
    fill:item.filled?'black':(item.opaque?'white':undefined),listening:false}));
 }
 group.on('mousedown touchstart',e=>{
  if(e.evt.touches?.length>1)return;
  e.cancelBubble=true;
  const press=studioPointer(e.evt);
  studioPress={node:group,grab:studioGrab(group,press)};
  if(selected!==item.id)selectStudio(item.id);
 });
 group.on('dragstart',e=>{
  const pointer=studioPointer(e.evt);
  const grab=studioPress?.node===group?studioPress.grab:studioGrab(group,pointer);
  studioDrag={node:group,item,pointer,grab,lastPosition:{x:item.x,y:item.y},previousFrame:null};
 });
 group.on('dragmove',e=>{
  if(studioDrag?.node!==group)return;
  studioDrag.pointer=studioPointer(e.evt);
  updateStudioDrag();
  queueStudioEdgeFrame();
 });
 group.on('dragend',()=>{
  stopStudioDrag();
  finishStudioTransform(group,item.id);
 });
 group.on('transformend',()=>finishStudioTransform(group,item.id));
 return group;
}
function studioPointer(event){
 const point=event.touches?.[0]??event.changedTouches?.[0]??event;
 return {x:point.clientX,y:point.clientY};
}
function studioGrab(node,pointer){
 const rect=$('#studio-paper').getBoundingClientRect(),scale=studioStage.scaleY();
 return {x:(pointer.x-rect.left)/scale-node.x(),y:(pointer.y-rect.top)/scale-node.y()};
}
function stopStudioDrag(){
 if(studioEdgeFrame)cancelAnimationFrame(studioEdgeFrame);
 studioEdgeFrame=0;
 studioDrag=null;
 studioPress=null;
}
function updateStudioDrag(){
 const {node,item,pointer,grab}=studioDrag;
 const rect=$('#studio-paper').getBoundingClientRect(),scale=studioStage.scaleY();
 const candidate=place({...item,x:(pointer.x-rect.left)/scale-grab.x,
  y:(pointer.y-rect.top)/scale-grab.y},item,studioOptions.snap);
 if(candidate)studioDrag.lastPosition={x:candidate.x,y:candidate.y};
 node.position(studioDrag.lastPosition);
 drawStudioGuides(node);
 sizeStudio();
}
function edgeSpeed(value,start,end){
 if(end<=start)return 0;
 const zone=Math.min(54,(end-start)/3);
 const fraction=limit((value-(end-zone))/zone,0,1)-limit((start+zone-value)/zone,0,1);
 return Math.sign(fraction)*fraction*fraction*1100;
}
function queueStudioEdgeFrame(){
 if(!studioEdgeFrame)studioEdgeFrame=requestAnimationFrame(scrollStudioDrag);
}
function scrollStudioDrag(now){
 studioEdgeFrame=0;
 if(!studioDrag?.node.isDragging())return;
 const viewport=$('#studio-scroll'),rect=viewport.getBoundingClientRect();
 const {pointer}=studioDrag;
 const right=Math.min(window.innerWidth,rect.left+viewport.clientWidth);
 const bottom=Math.min(window.innerHeight,rect.top+viewport.clientHeight);
 const vx=edgeSpeed(pointer.x,Math.max(0,rect.left),right);
 const vy=edgeSpeed(pointer.y,Math.max(0,rect.top),bottom);
 if(!vx&&!vy){studioDrag.previousFrame=null;return}
 const seconds=studioDrag.previousFrame===null?1/60:Math.min(.04,(now-studioDrag.previousFrame)/1000);
 studioDrag.previousFrame=now;
 const oldTop=viewport.scrollTop,oldLeft=viewport.scrollLeft;
 // Keep the runway ahead of a stationary pointer as the roll grows. It is
 // editing space only. The actual print extends only to the dropped artwork.
 if(vy>0&&artwork.automaticLength){
  const paper=$('#studio-paper').getBoundingClientRect();
  sizeStudio((rect.top+viewport.clientHeight-paper.top+vy*seconds+90)/studioStage.scaleY());
 }
 viewport.scrollBy(vx*seconds,vy*seconds);
 if(viewport.scrollTop!==oldTop||viewport.scrollLeft!==oldLeft){
  scrollStudioCanvas();
  updateStudioDrag();
 }
 queueStudioEdgeFrame();
}
function finishStudioTransform(node,id){
 const old=artwork.objects.find(item=>item.id===id);
 if(!old)return;
 const matrix=barcodeTypes.has(old.type)&&!linearTypes.has(old.type);
 const width=Math.max(1,Math.round(old.w*Math.abs(node.scaleX())));
 const height=matrix?width:Math.max(1,Math.round(old.h*Math.abs(node.scaleY())));
 let angle=Math.round(node.rotation());
 if(barcodeTypes.has(old.type))angle=Math.round(angle/90)*90;
 const result=place({...old,x:node.x(),y:node.y(),w:width,h:height,rotation:(angle%360+360)%360},old,studioOptions.snap);
 if(!result){renderStudio(true);return notice('This change exceeds the workspace or layer size limit, or overlaps another layer.',true)}
 if(JSON.stringify(old)===JSON.stringify(result)){renderStudio(false);return}
 commitStudio({...artwork,objects:artwork.objects.map(item=>item.id===id?result:item)},id);
}
function attachStudioHandles(){
 if(!studioTransformer)return;
 const item=activeObject(),node=studioNodes.get(selected);
 studioTransformer.nodes(node?[node]:[]);
 studioTransformer.keepRatio(Boolean(item&&(item.type==='image'||barcodeTypes.has(item.type)&&!linearTypes.has(item.type))));
 studioTransformer.rotationSnaps(item&&barcodeTypes.has(item.type)?[0,90,180,270]:[0,90,180,270]);
 studioTransformer.rotationSnapTolerance(item&&barcodeTypes.has(item.type)?45:5);
 studioTransformer.forceUpdate();
 studioTransformer.moveToTop();
}
function drawStudioGuides(node){
 studioGuide.destroyChildren();
 if(studioOptions.guides&&node){
  for(const line of [[node.x(),0,node.x(),studioLimits.max_height_dots],[0,node.y(),artwork.width,node.y()]]){
   studioGuide.add(new Konva.Line({points:line,dash:[5,5],stroke:'#c77119',strokeWidth:1}));
  }
 }
}
function scrollStudioCanvas(){
 if(!studioStage||studioClean)return;
 const viewport=$('#studio-scroll'),sheet=$('#studio-sheet'),paper=$('#studio-paper'),stage=$('#studio-stage');
 const view=viewport.getBoundingClientRect(),workspace=sheet.getBoundingClientRect();
 const x=limit(view.left+viewport.clientLeft-workspace.left,0,Math.max(0,sheet.clientWidth-studioStage.width()));
 const y=limit(view.top+viewport.clientTop-workspace.top,0,Math.max(0,sheet.clientHeight-studioStage.height()));
 stage.style.left=x+'px';stage.style.top=y+'px';
 studioStage.position({x:paper.offsetLeft-x,y:paper.offsetTop-y});
}
function paperStatus(length){
 const max=studioLimits.max_height_dots;
 $('#studio-size').textContent=artwork.width+' dots wide · '+paperMm(length)+' mm · Max '+paperMm(max)+' mm';
 const warning=$('#studio-length-warning');
 const text=length>=max?'Maximum print length reached.':length>=max*.9?'Approaching the maximum print length.':'';
 if(warning.textContent!==text){warning.textContent=text;warning.hidden=!text}
 $('#studio-extend').disabled=length>=max;
}
function sizeStudio(requestedHeight=0){
 if(!studioStage)return;
 const viewport=$('#studio-scroll');
 if(!viewport.clientWidth)return;
 const base=Math.min(1.35,(viewport.clientWidth-72)/artwork.width);
 const scale=Math.max(.25,base*studioOptions.zoom);
 const moving=studioDrag&&{...studioDrag.item,...studioDrag.lastPosition};
 const items=moving?artwork.objects.map(item=>item.id===moving.id?moving:item):artwork.objects;
 const printLength=artwork.automaticLength?Math.max(artwork.length,studioContentLength(items),items.length?1:0):artwork.length;
 const paperWidth=Math.round(artwork.width*scale);
 $('#studio-thermal').style.width=paperWidth+'px';
 paperStatus(printLength);
 if(studioClean)return;

 // Paper and workspace share dot coordinates. Only a viewport-sized portion
 // of the workspace has a canvas, even when layers sit far off the paper.
 const boxes=items.map(boxFor);
 const left=Math.floor(Math.min(0,...boxes.map(box=>box.left))*scale)-36;
 const top=Math.floor(Math.min(0,...boxes.map(box=>box.top))*scale)-36;
 const right=Math.ceil(Math.max(artwork.width,...boxes.map(box=>box.right))*scale)+36;
 const runway=Math.min(studioLimits.max_height_dots,Math.max(requestedHeight,studioDrag?.runway||0));
 if(studioDrag)studioDrag.runway=runway;
 const bottom=Math.ceil(Math.max(studioStartingPaper,printLength,runway,...boxes.map(box=>box.bottom))*scale)+90;
 const sheet=$('#studio-sheet'),paper=$('#studio-paper');
 const before=studioView&&paper.getBoundingClientRect();
 const width=Math.max(viewport.clientWidth,right-left),height=Math.max(viewport.clientHeight,bottom-top);
 const originX=Math.round(-left+(width-(right-left))/2),originY=-top;
 sheet.style.width=width+'px';sheet.style.height=height+'px';
 paper.style.left=originX+'px';paper.style.top=originY+'px';paper.style.width=paperWidth+'px';
 paper.style.height=Math.ceil((printLength||studioStartingPaper)*scale)+'px';
 if(before){
  const after=paper.getBoundingClientRect();
  viewport.scrollBy(after.left-before.left,after.top-before.top);
 }
 studioView=true;
 if(studioStage.width()!==viewport.clientWidth||studioStage.height()!==viewport.clientHeight)
  studioStage.size({width:viewport.clientWidth,height:viewport.clientHeight});
 if(studioStage.scaleY()!==scale)studioStage.scale({x:scale,y:scale});
 scrollStudioCanvas();
 $('#studio-paper-end').hidden=printLength===0;
}
function renderStudio(panel=true){
 if(!studioStage)return;
 sizeStudio();
 studioGuide.destroyChildren();
 studioTransformer.nodes([]);
 for(const node of studioNodes.values())node.destroy();
 studioNodes.clear();
 for(const item of artwork.objects){
  const group=studioNode(item);studioNodes.set(item.id,group);studioLayer.add(group);
 }
 attachStudioHandles();
 studioLayers();
 if(panel)studioPanel();else studioObjectWarning();
 $('#studio-empty').hidden=Boolean(artwork.objects.length)||studioClean;
 $('#studio-undo').disabled=!studioUndo.length;$('#studio-redo').disabled=!studioRedo.length;
 $('#studio-print').disabled=!artwork.objects.length;
 const length=$('#studio-length');
 length.max=paperMm(studioLimits.max_height_dots);
 length.value=studioLength()?paperMm(studioLength()):'';
 $('#studio-auto-length').checked=artwork.automaticLength;
 $('#studio-title').value=artwork.title;
}
function showStudio(){
 if(!artwork)artwork=studioBlank();
 if(!studioStage||!$('#studio-scroll').clientWidth)return;
 if(!artwork.objects.length&&artwork.width!==printableWidth())artwork=studioBlank();
 if(artwork.objects.length&&artwork.width!==printableWidth()){
  try{loadStudioDesign(artwork)}catch(err){notice(err.message,true)}
 }else renderStudio();
}
function scheduleStudio(){
 const version=++studioEpoch;
 previewAt=-1;
 $('#studio-render').textContent=artwork.objects.length?'Updating thermal preview…':'';
 clearTimeout(studioRenderTimer);
 if(!artwork.objects.length){
  studioWarnings={};
  $('#studio-thermal').removeAttribute('src');return;
 }
 if(!studioRequest)studioRenderTimer=setTimeout(()=>previewStudio(version),210);
}
async function previewStudio(version){
 if(version!==studioEpoch||studioRequest||!artwork.objects.length)return;
 studioRequest=true;
 try{
  const data=await api('/api/studio/preview','POST',{design:artwork});
  if(studioEpoch!==version)return;
  const image=new Image();image.src='data:image/png;base64,'+data.image;
  const tiles=Object.entries(data.tiles).map(async ([key,value])=>{
   const part=new Image();part.src='data:image/png;base64,'+value;await part.decode();return [key,part];
  });
  const [,ready]=await Promise.all([image.decode(),Promise.all(tiles)]);
  if(studioEpoch!==version)return;
  studioTiles=new Map(ready);
  studioWarnings=data.warnings||{};studioCapacities=data.capacities||{};
  const thermal=$('#studio-thermal');
  thermal.src=image.src;
  previewAt=version;
  const count=Object.keys(studioWarnings).length;
  $('#studio-render').textContent=count?count+(count===1?' layer needs attention':' layers need attention'):'Thermal preview ready';
  // Keep the actively dragged node and its handles until the gesture ends.
  if(!Konva.isDragging()&&!studioTransformer.isTransforming()){
   for(const item of artwork.objects){
    const node=studioNodes.get(item.id),tile=studioTiles.get(item.id);
    if(!node||!tile)continue;
    node.getChildren().slice(1).forEach(child=>child.destroy());
    node.add(new Konva.Image({x:-item.w/2,y:-item.h/2,width:item.w,height:item.h,image:tile,listening:false}));
   }
   attachStudioHandles();
  }
  studioObjectWarning();
 }catch(error){
  if(version===studioEpoch)$('#studio-render').textContent=error.message
 }finally{
  studioRequest=false;
  if(version!==studioEpoch&&artwork.objects.length)studioRenderTimer=setTimeout(()=>previewStudio(studioEpoch),210);
 }
}
function toggleStudioPreview(){
 studioClean=!studioClean;
 $('#studio-clean').setAttribute('aria-pressed',studioClean);
 $('#studio-clean').textContent=studioClean?'Edit artwork':'Thermal preview';
 const viewport=$('#studio-scroll');
 if(studioClean){
  studioEditScroll={left:viewport.scrollLeft,top:viewport.scrollTop};
  const paperY=$('#studio-paper').offsetTop;
  $('#studio-sheet').hidden=true;
  $('#studio-thermal').hidden=false;
  viewport.scrollTop=Math.max(0,studioEditScroll.top-paperY);
 }else{
  $('#studio-sheet').hidden=false;
  $('#studio-thermal').hidden=true;
  studioView=false;
 }
 $('#studio-empty').hidden=Boolean(artwork.objects.length)||studioClean;
 sizeStudio();
 if(!studioClean){viewport.scrollTo(studioEditScroll);scrollStudioCanvas()}
 if(studioClean&&previewAt!==studioEpoch&&!studioRequest){
  clearTimeout(studioRenderTimer);previewStudio(studioEpoch);
 }
}

function editStudioPhoto(file,id){
 if(insertingPhoto)return;
 const item=artwork.objects.find(obj=>obj.id===id);
 if(!item&&!file)return;
 if(!item&&artwork.objects.filter(obj=>obj.type==='image'&&!obj.logo).length>=Number(settings.max_images_per_receipt)){
  return notice('The station has reached its photo limit for this receipt.',true);
 }
 const stored=item&&studioSources.get(studioPhotoKey(item));
 const row={...stored,...(item&&photoFields(item)),fullWidth:stored?.fullWidth??true};
 insertingPhoto=true;
 openImageEditor(row,file,result=>{
  const ratio=Math.min(1,(artwork.width*.68)/result.width,220/result.height);
  const w=Math.max(1,Math.round(result.width*ratio)),h=Math.max(1,Math.round(result.height*ratio));
  const photo={...photoFields(result),transparent:result.remove_white||(item?.transparent??Boolean(result.mask))};
  const key=studioPhotoKey(photo);
  if(id){
   const live=artwork.objects.find(obj=>obj.id===id);
   if(live){
    studioSources.set(key,result);studioTiles.delete(id);
    studioChange(live,{...photo,white_tolerance:result.white_tolerance,remove_white:result.remove_white});
   }
  }else{
   studioSources.set(key,result);
   const added=studioNew('image',{...photo,w,h});
   if(added)scrollToObject(added);else studioSources.delete(key);
  }
 }).finally(()=>{insertingPhoto=false});
}

function checkedDesign(doc){
 if(!doc||doc.version!==1||!Array.isArray(doc.objects)||doc.objects.length>studioMaxObjects||
  typeof doc.width!=='number'||!Number.isInteger(doc.width)||doc.width<128||doc.width>512||
  typeof doc.title!=='string'||doc.title.length>64||!Number.isFinite(doc.length)||doc.length<0||doc.length>studioLimits.max_height_dots||
  (doc.automaticLength!==undefined&&typeof doc.automaticLength!=='boolean'))
  throw Error('This is not a supported Meme Studio design.');
 const ids=new Set();
 const result={version:1,width:printableWidth(),title:doc.title,length:Math.round(doc.length),
  automaticLength:doc.automaticLength!==false,objects:[]};
 for(const source of doc.objects){
  if(!source||!Object.hasOwn(studioTypes,source.type)||!(/^[A-Za-z0-9_-]{1,40}$/).test(source.id)||ids.has(source.id))
   throw Error('Invalid object in the template.');
  ids.add(source.id);
  const item={id:source.id,type:source.type};
  for(const [key,min,max] of studioGeometryLimits()){
   if(typeof source[key]!=='number'||!Number.isFinite(source[key])||source[key]<min||source[key]>max)
    throw Error('A layer has invalid position or size.');
   item[key]=key==='x'||key==='y'?Math.round(source[key]*100)/100:Math.round(source[key]);
  }
  for(const key of ['size','spacing','module','aztec_ecc','weight'])if(Number.isInteger(source[key]))item[key]=source[key];
  for(const key of ['bold','underline','inverse','opaque','filled','hri','transparent','logo','glyph_rotate','remove_white'])if(typeof source[key]==='boolean')item[key]=source[key];
  for(const [key,allowed] of [['font',['sans','mono','serif']],['align',['left','center','right']],['ecc',['L','M','Q','H']]])
   if(allowed.includes(source[key]))item[key]=source[key];
  if(typeof source.text==='string'&&source.text.length<=2953)item.text=source.text;
  for(const [key,cap] of [['image',131072],['mask',Math.floor((3*512*1024+16*1024)*4/3)]]){
   const value=source[key];
   if(value===undefined||value==='')continue;
   if(typeof value!=='string'||value.length>cap||!/^[A-Za-z0-9+/]+={0,2}$/.test(value))throw Error('Invalid embedded PNG.');
   item[key]=value;
  }
  if(source.white_tolerance!==undefined){
   if(!item.mask||!Number.isInteger(source.white_tolerance)||source.white_tolerance<0||source.white_tolerance>64)
    throw Error('Invalid photo background settings.');
   item.white_tolerance=source.white_tolerance;
  }
  result.objects.push(item);
 }
 if(result.objects.reduce((sum,item)=>sum+item.w*item.h,0)>studioLimits.max_layer_pixels)
  throw Error('This design has too many large layers.');
 return result;
}
function loadStudioDesign(design){
 const doc=checkedDesign(design);
 studioTiles.clear();studioWarnings={};studioCapacities={};
 commitStudio(doc,null);
 if(studioClean)toggleStudioPreview();
}
const studioTemplateKey='fmi-printpet-meme-templates-v1';
function studioTemplates(){
 try{return JSON.parse(localStorage.getItem(studioTemplateKey)||'{}')||{}}
 catch{return {}}
}
function updateStudioTemplates(selectedName){
 const select=$('#studio-template-list');
 select.replaceChildren(new Option('Choose a template',''));
 for(const name of Object.keys(studioTemplates()).sort())select.add(new Option(name,name));
 if(selectedName)select.value=selectedName;
}
function previewPositionTouch(){
 let pinch=null,pan=null;
 studioStage.on('touchstart',e=>{
  const [a,b]=e.evt.touches;
  if(b){
   for(const node of studioNodes.values())if(node.isDragging())node.stopDrag();
   pinch={distance:Math.hypot(a.clientX-b.clientX,a.clientY-b.clientY),zoom:studioOptions.zoom};
  }else if(a&&e.target===studioStage){
   const viewport=$('#studio-scroll');
   pan={x:a.clientX,y:a.clientY,left:viewport.scrollLeft,top:viewport.scrollTop};
  }
 });
 studioStage.on('touchmove',e=>{
  const [a,b]=e.evt.touches;
  if(pinch&&b){
   const zoom=pinch.zoom*Math.hypot(a.clientX-b.clientX,a.clientY-b.clientY)/pinch.distance;
   studioOptions.zoom=limit(zoom,.6,1.6);sizeStudio();
  }else if(pan&&a)$('#studio-scroll').scrollTo(pan.left+pan.x-a.clientX,pan.top+pan.y-a.clientY);
 });
 studioStage.on('touchend touchcancel',()=>{pinch=null;pan=null});
}

function initStudio(){
 artwork=studioBlank();
 studioStage=new Konva.Stage({container:'studio-stage',width:320,height:300});
 studioLayer=new Konva.Layer({imageSmoothingEnabled:false});
 studioGuide=new Konva.Layer({listening:false});
 studioTransformer=new Konva.Transformer({flipEnabled:false,anchorSize:16,anchorFill:'#fff4db',anchorStroke:'#855314',
  borderStroke:'#b16125',rotateAnchorOffset:28,ignoreStroke:true,padding:2});
 studioStage.add(studioLayer,studioGuide);studioLayer.add(studioTransformer);
 studioStage.on('mousedown touchstart',e=>{if(e.target===studioStage)selectStudio(null)});
 previewPositionTouch();
 const viewport=$('#studio-scroll');
 new ResizeObserver(()=>sizeStudio()).observe(viewport);
 viewport.addEventListener('scroll',scrollStudioCanvas,{passive:true});
 $('#studio-add-text').onclick=()=>studioNew('text');
 $('#studio-add-stamp').onclick=()=>studioNew('stamp');
 for(const id of ['#studio-add-code','#studio-add-shape'])$(id).onchange=e=>{
  if(e.target.value)studioNew(e.target.value);e.target.value='';
 };
 $('#studio-upload').onchange=e=>{if(e.target.files[0])editStudioPhoto(e.target.files[0]);e.target.value=''};
 $('#studio-clean').onclick=toggleStudioPreview;
 $('#studio-remove').onclick=removeStudio;
 $('#studio-duplicate').onclick=duplicateStudio;
 $('#studio-rotate').onclick=()=>{const item=activeObject();if(item)studioChange(item,{rotation:(item.rotation+90)%360})};
 $all('#studio-layer-actions [data-layer]').forEach(button=>button.onclick=()=>studioReorder(button.dataset.layer));
 for(const key of ['prevent','snap','guides'])$('#studio-'+key).onchange=e=>{
  studioOptions[key]=e.target.checked;
  if(key==='prevent'&&studioOptions[key])notice('Overlap prevention applies to future placement and movement.');
 };
 $('#studio-zoom').onchange=e=>{studioOptions.zoom=Number(e.target.value);sizeStudio()};
 $('#studio-undo').onclick=()=>useStudioHistory(studioUndo,studioRedo);
 $('#studio-redo').onclick=()=>useStudioHistory(studioRedo,studioUndo);
 $('#studio-length').onchange=e=>{
  const input=e.target;
  if(!input.checkValidity()){input.reportValidity();return}
  const mm=Number(input.value),max=studioLimits.max_height_dots;
  if(mm===paperMm(studioLength())&&mm!==0){input.value=mm;return}
  const requested=mm===paperMm(max)?max:paperDots(mm);
  if(artwork.automaticLength&&mm&&requested<studioContentLength())
   notice('Artwork fills '+paperMm(studioContentLength())+' mm with automatic paper length enabled.');
  const length=artwork.automaticLength?requested:requested||studioStartingPaper;
  if(length!==artwork.length)commitStudio({...artwork,length});else input.value=paperMm(studioLength());
 };
 $('#studio-auto-length').onchange=e=>{
  const automaticLength=e.target.checked;
  const length=automaticLength?artwork.length:studioLength()||studioStartingPaper;
  commitStudio({...artwork,automaticLength,length});
 };
 $('#studio-extend').onclick=()=>{
  const length=Math.min(studioLimits.max_height_dots,studioLength()+paperDots(studioExtensionMm));
  if(length!==artwork.length)commitStudio({...artwork,length});
 };
 $('#studio-fit').onclick=()=>{
  const length=artwork.automaticLength?0:studioContentLength()||studioStartingPaper;
  if(length!==artwork.length)commitStudio({...artwork,length});
 };
 $('#studio-title').onchange=e=>commitStudio({...artwork,title:e.target.value.trim()||'Meme Studio'});
 $('#studio-save').onclick=()=>{
  const name=$('#studio-title').value.trim();
  if(!name)return notice('Enter an artwork name to save the template.',true);
  const data={...studioTemplates(),[name]:{...artwork,title:name}};
  try{localStorage.setItem(studioTemplateKey,JSON.stringify(data));updateStudioTemplates(name);notice('Meme Studio template saved.')}
  catch{notice('Browser storage is full. Export the design as JSON.',true)}
 };
 $('#studio-load').onclick=()=>{
  const name=$('#studio-template-list').value;
  try{if(!name)throw Error('Choose a template first.');loadStudioDesign(studioTemplates()[name]);notice('Meme Studio template loaded.')}
  catch(err){notice(err.message,true)}
 };
 $('#studio-delete-template').onclick=()=>{
  const name=$('#studio-template-list').value;
  if(!name||!confirm('Delete template '+name+'?'))return;
  const all=studioTemplates();delete all[name];localStorage.setItem(studioTemplateKey,JSON.stringify(all));updateStudioTemplates();
 };
 $('#studio-export').onclick=()=>downloadReceiptJson({format:'fmi-meme-studio-v1',design:artwork},'print-pet-meme.json');
 $('#studio-import').onchange=async e=>{
  const file=e.target.files[0];e.target.value='';
  if(!file)return;
  try{
   if(file.size>4*1024*1024)throw Error('Template file is too big.');
   const data=JSON.parse(await file.text());
   if(data.format!=='fmi-meme-studio-v1')throw Error('This file is not a Meme Studio template.');
   loadStudioDesign(data.design);notice('Meme Studio template imported.');
  }catch(error){notice(error.message,true)}
 };
 $('#studio-print').onclick=async e=>{
  const button=e.currentTarget;button.disabled=true;
  try{
   const result=await api('/api/studio','POST',{design:artwork,...printCredentials()});
   notice('Artwork queued as receipt #'+result.id);printAccepted(result);
  }catch(err){notice(err.message,true)}
  finally{button.disabled=!artwork.objects.length}
 };
 $('#open-studio').onclick=async e=>{
  const button=e.currentTarget;button.disabled=true;
  try{
   if(artwork.objects.length&&!confirm('Replace the current Meme Studio artwork? You can undo this in Meme Studio.'))return;
   const result=await api('/api/studio/convert','POST',customData());
   loadStudioDesign(result.design);location.hash='studio';notice('Receipt opened as editable layers in Meme Studio.');
  }catch(err){notice(err.message,true)}
  finally{button.disabled=false}
 };
 document.addEventListener('keydown',e=>{
  if(location.hash!=='#studio'||$('#image-editor').open||e.target.closest('input,textarea,select,[contenteditable]'))return;
  const key=e.key.toLowerCase(),shortcut=e.ctrlKey||e.metaKey;
  if(shortcut&&(key==='z'||key==='y')){e.preventDefault();if(e.shiftKey||key==='y')useStudioHistory(studioRedo,studioUndo);else useStudioHistory(studioUndo,studioRedo);return}
  const item=activeObject();
  if(!item)return;
  if(shortcut&&key==='d'){e.preventDefault();duplicateStudio()}
  else if(key==='delete'){e.preventDefault();removeStudio()}
  else if(key.startsWith('arrow')){
   e.preventDefault();const step=e.shiftKey?8:1;
   studioChange(item,{x:item.x+(key==='arrowright'?step:key==='arrowleft'?-step:0),
    y:item.y+(key==='arrowdown'?step:key==='arrowup'?-step:0)},false);
  }
 });
 updateStudioTemplates();showStudio();
}
