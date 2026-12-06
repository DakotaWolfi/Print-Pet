'use strict';

const studioTypes={text:'Text',stamp:'Warning stamp',image:'Photo',qr:'QR Code',code128:'Code 128',ean13:'EAN-13',
 datamatrix:'DataMatrix',aztec:'Aztec',frame:'Frame',rectangle:'Rectangle',ellipse:'Ellipse',
 line:'Horizontal line',vertical:'Vertical line',separator:'Separator',drawing:'Drawing',sticker:'Sticker'};
const studioLimits={max_height_dots:12000,max_layer_width:4096,max_layer_height:6000,
 max_layer_pixels:3000000,workspace_overhang:4096,dpi:180,qr_default_module:4,qr_small_module:3,qr_quiet_modules:4};
const studioStartingPaper=240;
const studioExtensionMm=100;
const studioMaxObjects=82;
const studioFonts={sans:'Sans serif',mono:'Terminal monospace',serif:'Serif',technical:'Condensed technical',headline:'Bold headline',decorative:'Condensed decorative serif'};
const studioFamilies={sans:'DejaVu Sans',mono:'DejaVu Sans Mono',serif:'DejaVu Serif',technical:'DejaVu Sans',headline:'DejaVu Sans',decorative:'DejaVu Serif'};
const studioOptions={prevent:false,snap:false,align:true,guides:false,autoscroll:true,zoom:1};
let artwork,studioStage,studioLayer,studioGuide,studioTransformer,selected=null;
let studioUndo=[],studioRedo=[],studioNodes=new Map(),studioTiles=new Map(),studioSources=new Map();
let studioWarnings={},studioCapacities={},studioRenderTimer,studioEpoch=0,studioRequest=false,studioClean=false;
let previewAt=-1, restoredStudioPreview=null;
let insertingPhoto=false;
let studioPress,studioDrag,studioEdgeFrame=0;
let studioView,studioEditScroll,studioResizeLength;
let studioQrSizes={},studioQrDecoded={};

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
 const pixel=edge=>Math.floor(edge+.500000001);
 const boxes=items.filter(item=>!item.hidden).map(boxFor).filter(box=>pixel(box.left)<artwork.width&&pixel(box.right)>0);
 return Math.min(studioLimits.max_height_dots,Math.max(0,...boxes.map(box=>pixel(box.bottom))));
}
function studioLength(){
 return artwork.automaticLength?Math.max(artwork.length,studioContentLength(),artwork.objects.length?1:0):artwork.length;
}
function paperMm(dots){return Math.round(dots*25.4/studioLimits.dpi)}
function paperDots(mm){return Math.round(mm*studioLimits.dpi/25.4)}
function collisions(item){
 const b=boxFor(item);
 return artwork.objects.filter(other=>other.id!==item.id&&!other.hidden).reduce((area,other)=>{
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
function place(item,old=null){
 const candidate={...item,x:Math.round(item.x*100)/100,y:Math.round(item.y*100)/100};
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
function studioPhotoKey(item){return [item.image,item.mask,item.white_tolerance,item.remove_white,item.dither,item.dither_threshold].join(':')}
function commitStudio(next, nextSelected=selected, {panel=true,remember=true,ids=null}={}){
 if(remember){
  preserveHistory(studioUndo,artwork);
  studioRedo=[];
 }
 const previous=selected;
 artwork=next;
 const intended=ids??(nextSelected===previous?[...studioSelection]:nextSelected?[nextSelected]:[]);
 setStudioSelection(intended.filter(id=>artwork.objects.some(item=>item.id===id)),nextSelected);
 retainStudioAssets();
 renderStudio(panel);
 scheduleStudio();
 scheduleDraft("studio");
}
function studioChange(item, patch, panel=true){
 if(item.locked&&Object.keys(patch).some(key=>['x','y','w','h','rotation','module'].includes(key)))
  return notice('Unlock this layer to change its geometry.',true);
 const next={...item,...patch};
 if(next.compact&&patch.module!==undefined)next.w=next.h=next.module*(studioQrSizes[item.id]||item.w/item.module);
 if(JSON.stringify(item)===JSON.stringify(next))return;
 const positioned=place(next,item);
 if(!positioned){notice('This change exceeds the workspace or layer size limit, or overlaps another layer.',true);renderStudio(true);return}
 if((item.type==='stamp'||barcodeTypes.has(item.type))&&Object.keys(patch).some(key=>!['x','y','rotation'].includes(key)))studioTiles.delete(item.id);
 commitStudio({...artwork,objects:artwork.objects.map(obj=>obj.id===item.id?positioned:obj)},item.id,{panel});
}
function useStudioHistory(from,to){
 if(!from.length)return;
 preserveHistory(to,artwork);
 commitStudio(from.pop(),selected,{remember:false});
}
function removeStudio(){
 if(!studioSelection.size)return;
 commitStudio({...artwork,objects:artwork.objects.filter(item=>!studioSelection.has(item.id)||item.locked)},null);
}
function studioNew(kind,patch={}){
 if(artwork.objects.length>=studioMaxObjects)return notice('This design has reached the layer limit.',true);
 if(studioClean)toggleStudioPreview();
 const docWidth=artwork.width;
 const isCode=barcodeTypes.has(kind);
 const initialQrSize=(21+2*studioLimits.qr_quiet_modules)*studioLimits.qr_default_module;
 const w=Math.min(docWidth, isCode?(kind==='qr'?initialQrSize:linearTypes.has(kind)?270:120):kind==='stamp'?Math.min(180,docWidth*.9):196);
 const h=isCode?(linearTypes.has(kind)?84:w):kind==='text'?70:kind==='stamp'?58:kind==='line'||kind==='separator'?14:90;
 let item={id:studioId(),type:kind,x:docWidth/2,y:Math.max(50,studioLength()/2),w,h,rotation:kind==='stamp'?350:0,...patch};
 if(isCode)Object.assign(item,{text:kind==='ean13'?'':(patch.text||''),module:kind==='qr'?studioLimits.qr_default_module:2,ecc:'M',aztec_ecc:23,hri:false,
  ...(kind==='qr'?{compact:true}:{}),...patch});
 else if(kind==='text'||kind==='stamp')Object.assign(item,{text:kind==='stamp'?'WARNING':'Your text',size:kind==='stamp'?Math.min(25,Math.floor(w/6)):28,
  font:'sans',align:kind==='stamp'?'center':'left',bold:kind==='stamp',underline:false,inverse:false,opaque:false,
  ...(kind==='stamp'?{border:true,weight:3}:{}),...patch});
 else if(shapeTypes.has(kind)||kind==='rectangle'||kind==='ellipse')Object.assign(item,{weight:3,filled:false,opaque:false,...patch});
 if(kind==='vertical')item.w=12;
 if(!patch.keepPosition&&(!artwork.objects.length||kind==='image'||kind==='qr'))item.y=Math.max(item.y,boxFor(item).h+10);
 delete item.keepPosition;
 if(studioOptions.prevent&&!patch.keepPosition)item.y=studioLength()+boxFor(item).h+6;
 const placed=place(item);
 if(!placed)return notice('There is no room for this layer within the workspace and layer size limits.',true);
 commitStudio({...artwork,objects:[...artwork.objects,placed]},item.id);
 return placed;
}

function studioLabel(item){
 const text=item.text?.trim().split('\n')[0];
 return item.name||studioTypes[item.type]+(text?' · '+text:item.sticker?' · '+item.sticker:'');
}
const textMetrics=document.createElement('canvas').getContext('2d');
function minimumTextHeight(item,text){
 const inset=item.type==='stamp'?(item.border===false?5:Math.max(7,(item.weight??3)+3)):1;
 const family='"'+(studioFamilies[item.font]||'DejaVu Sans')+'",sans-serif';
 textMetrics.font=(item.italic?'italic ':'')+(item.bold||item.font==='headline'?'bold ':'')+item.size+'px '+family;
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
  if(opts.type==='checkbox'){input.checked=Boolean(item[key]??opts.default);wrapper.classList.add('check')}
  else input.value=item[key]??opts.default??'';
  const isNumeric=opts.type==='number'||opts.number;
  input.addEventListener('change',()=>{
   if(!input.checkValidity()){input.reportValidity();return}
   const value=opts.type==='checkbox'?input.checked:isNumeric?Number(input.value):input.value;
   const current=activeObject();
   if(!current)return;
   if(key==='text'){clearTimeout(input.commitTimer);studioTextChange(current,value);return}
   let patch={[key]:value};
   if(barcodeTypes.has(current.type)&&!linearTypes.has(current.type)&&(key==='h'||key==='w'))patch=codeResize(current,value);
   studioChange(current,patch,false);
   if(key==='h'||key==='w'){
    for(const dim of ['h','w']){const entry=properties.querySelector('[data-property='+dim+']');if(entry)entry.value=activeObject()?.[dim]}
   }
   if((key==='h'||key==='w')&&current.compact)properties.querySelector('[data-property=module]').value=activeObject().module;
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
 field('Layer name','name',{length:48});
 if(item.type==='image'){
  const actions=document.createElement('div');actions.className='controls';
  const edit=document.createElement('button'),replace=document.createElement('button'),upload=document.createElement('input');
  edit.type=replace.type='button';edit.className=replace.className='secondary';
  edit.textContent='Edit image';replace.textContent='Replace image';
  upload.type='file';upload.accept=$('#studio-upload').accept;upload.hidden=true;
  edit.onclick=()=>editStudioPhoto(null,item.id);
  replace.onclick=()=>upload.click();
  upload.onchange=async()=>{const file=upload.files[0];try{if(file)await editStudioPhoto(file,item.id)}finally{upload.value=''}};
  actions.append(edit,replace,upload);properties.append(actions);
  field('Keep transparent regions','transparent',{type:'checkbox'});
 }else if(barcodeTypes.has(item.type)){
  field('Code content','text',{type:'textarea',length:{qr:2953,aztec:1914,datamatrix:1558,ean13:30,code128:253}[item.type],full:true});
  const info=document.createElement('p');info.className='barcode-feedback';info.id='studio-code-feedback';properties.insertBefore(info,fields);
  field('Module size','module',{type:'number',min:item.compact?2:1,max:8});
  if(item.type==='datamatrix'){
   const hint=document.createElement('p');hint.className='small';
   hint.textContent='Dense DataMatrix symbols may be difficult to scan on thermal paper. Consider using a QR code for better general smartphone compatibility.';
   fields.after(hint);
  }
  field('Transparent background','transparent',{type:'checkbox'});
  if(item.type==='qr'){
   field('Error correction','ecc',{choices:{L:'L · Low',M:'M · Medium',Q:'Q · Quartile',H:'H · High'}});
   const qrSize=document.createElement('p');qrSize.className='small';qrSize.id='studio-qr-size';fields.after(qrSize);
   const qrCheck=document.createElement('p');qrCheck.className='small';qrCheck.id='studio-qr-check';qrCheck.setAttribute('role','status');qrSize.after(qrCheck);
  }
  if(item.type==='aztec')field('Error correction (%)','aztec_ecc',{type:'number',min:5,max:95});
  if(linearTypes.has(item.type))field('Show code text','hri',{type:'checkbox'});
  studioBarcodeStatus(item);
 }else if(item.type==='text'||item.type==='stamp'){
  field('Text','text',{type:'textarea',length:512,full:true});
  field('Size in dots','size',{type:'number',min:9,max:96});
  field('Font','font',{choices:studioFonts});
  field('Alignment','align',{choices:{left:'Left',center:'Center',right:'Right'}});
  for(const [label,key] of [['Bold','bold'],['Italic','italic'],['Underline','underline'],['White text','white_text'],['White on black','inverse'],['Opaque background','opaque']])field(label,key,{type:'checkbox'});
  field('Outline thickness (dots)','outline',{type:'number',min:0,max:8,default:0});
  field('Letter spacing (dots)','letter_spacing',{type:'number',min:0,max:16,default:0});
  field('Line spacing (dots)','spacing',{type:'number',min:0,max:64,default:0});
  if(item.type==='stamp'){
   field('Rectangular border','border',{type:'checkbox',default:true});
   field('Border thickness (dots)','weight',{type:'number',min:1,max:18,default:3});
  }
 }else if(item.type!=='drawing'&&item.type!=='sticker'){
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
 const over=item.type==='qr'&&!item.compact&&Number.isInteger(capacity)&&bytes>capacity;
 const problem=basicBarcodeMessage(item);
 const count=(item.text||'').length+' characters · '+bytes+' bytes';
 node.textContent=problem||(over?count+' · '+(bytes-capacity)+' bytes over':
  count+(item.type==='qr'&&Number.isInteger(capacity)?' · '+Math.max(0,capacity-bytes)+' bytes left':''));
 node.classList.toggle('error',Boolean(problem||over));
 if(item.type==='qr'){
  const target=studioLimits.qr_default_module,quiet=studioLimits.qr_quiet_modules;
  const total=studioQrSizes[item.id]||21+2*quiet;
  const mm=(modules,dots)=>(modules*dots*25.4/studioLimits.dpi).toFixed(1)+' mm';
  const size=$('#studio-qr-size'),check=$('#studio-qr-check');
  const small=item.module<studioLimits.qr_small_module;
  size.textContent=`${item.module} dots/module · ${mm(total-2*quiet,item.module)} symbol · ${mm(total,item.module)} with quiet zone. `+
   `Recommended minimum at ${target} dots/module: ${mm(total-2*quiet,target)} symbol, ${mm(total,target)} including quiet zone.`;
  size.classList.toggle('error',small);
  const decoded=previewAt===studioEpoch?studioQrDecoded[item.id]:undefined;
  check.textContent=decoded===true?'Digital raster decoded. Confirm by scanning the printed QR.':
   decoded===false?'Digital raster did not decode.':previewAt===studioEpoch?'Digital raster check unavailable for this layout.':'Digital raster check pending.';
  if(!item.text?.trim())check.textContent='';
 }
}
function studioObjectWarning(){
 const warning=$('#studio-object-warning');
 warning.textContent=studioWarnings[selected]||'';
 const item=activeObject();
 if(item&&barcodeTypes.has(item.type))studioBarcodeStatus(item);
}
function selectStudio(id,extend=false,solo=false,retain=false){
 adjustStudioSelection(id,extend,solo,retain);
 attachStudioHandles();
 studioLayers();
 studioPanel();
}
function studioLayers(){
 const list=$('#studio-layers');list.replaceChildren();
 for(const item of [...artwork.objects].reverse()){
  const li=document.createElement('li'),button=document.createElement('button');
  button.type='button';button.textContent=studioLabel(item);
  button.setAttribute('aria-pressed',studioSelection.has(item.id));
  const flags=[item.group?'Grouped':'',item.locked?'Locked':'',item.hidden?'Hidden':''].filter(Boolean);
  if(flags.length)button.dataset.layerFlags=flags.join(' · ')+' — ';
  const box=boxFor(item),outside=box.right<=0||box.left>=artwork.width||box.bottom<=0||box.top>=studioLength();
  button.toggleAttribute('data-off-paper',outside);
  button.title=button.textContent+(outside?' · Off paper':'');
  button.onclick=event=>selectStudio(item.id,event.shiftKey||$('#studio-multi').checked,event.altKey);
  li.append(button);list.append(li);
 }
 $('#studio-layer-actions').hidden=!activeObject();
 $('#studio-selection-tools').hidden=!activeObject();
 const items=selectedLayers(),multi=$('#studio-multi').checked;
 $('#studio-select-actions').hidden=!multi&&items.length<2&&!items.some(item=>item.group);
 $('#studio-selected-count').textContent=items.length+' selected';
 $('#studio-group').disabled=items.length<2;
 $('#studio-ungroup').hidden=!items.some(item=>item.group);
 $('#studio-exit-select').hidden=!multi;
 for(const [id,node] of studioNodes){
  const picked=multi&&studioSelection.has(id);
  node.getChildren()[0].setAttrs({stroke:picked?'#ad6500':undefined,strokeWidth:picked?2:0,dash:[5,4],strokeScaleEnabled:false});
 }
 $('#studio-lock').textContent=items.length&&items.every(item=>item.locked)?'Unlock':'Lock';
 $('#studio-hide').textContent=items.length&&items.every(item=>item.hidden)?'Show':'Hide';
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
 const items=[...artwork.objects],group=selectedLayers();
 if(!group.length)return;
 const included=item=>studioSelection.has(item.id);
 if(direction==='front'||direction==='back'){
  const rest=items.filter(item=>!included(item));
  commitStudio({...artwork,objects:direction==='front'?[...rest,...group]:[...group,...rest]});return;
 }
 const step=direction==='up'?-1:1;
 for(let i=step===1?1:items.length-2;i>=0&&i<items.length;i+=step){
  if(included(items[i])&&!included(items[i-step]))[items[i],items[i-step]]=[items[i-step],items[i]];
 }
 commitStudio({...artwork,objects:items});
}
function duplicateStudio(){duplicateStudioSelection()}

function stampStudioVisual(group,item){
 const scaleX=Math.max(.001,Math.abs(group.scaleX())),scaleY=Math.max(.001,Math.abs(group.scaleY()));
 const w=item.w*scaleX,h=item.h*scaleY;
 const border=item.border!==false,weight=item.weight??3,inset=border?Math.max(7,weight+3):5;
 let art=group.findOne('.studio-stamp-art');
 if(!art){
  group.getChildren().slice(1).forEach(child=>child.destroy());
  art=new Konva.Group({name:'studio-stamp-art',listening:false});
  art.add(new Konva.Rect(),new Konva.Text());group.add(art);
 }
 art.setAttrs({x:-item.w/2,y:-item.h/2,scaleX:1/scaleX,scaleY:1/scaleY});
 const [frame,text]=art.getChildren(),color=item.inverse?'white':'black';
 frame.setAttrs({width:w,height:h,fill:item.inverse?'black':item.opaque?'white':undefined,
  stroke:border?color:undefined,strokeWidth:border?weight:0});
 text.setAttrs({x:inset,y:inset,width:Math.max(1,w-2*inset),height:Math.max(1,h-2*inset),
  text:item.text,fontFamily:studioFamilies[item.font],fontSize:item.size,
  fontStyle:[item.italic?'italic':'',item.bold||item.font==='headline'?'bold':''].filter(Boolean).join(' ')||'normal',
  letterSpacing:item.letter_spacing||0,textDecoration:item.underline?'underline':'',align:item.align,fill:item.white_text?'white':color});
}

function studioNode(item){
 const group=new Konva.Group({x:item.x,y:item.y,id:item.id,rotation:item.rotation,draggable:!item.locked&&$('#studio-tool').value==='select'});
 const w=item.w,h=item.h,x=-w/2,y=-h/2;
 // A transparent hit rectangle keeps empty parts of frames and transparent photos selectable.
 group.add(new Konva.Rect({x,y,width:w,height:h,fill:'rgba(0,0,0,0.001)'}));
 const tile=studioTiles.get(item.id);
 if(tile)group.add(new Konva.Image({x,y,width:w,height:h,image:tile,listening:false}));
 else if(item.type==='drawing'){
  group.add(new Konva.Image({x,y,width:w,height:h,image:drawingCanvas(item),listening:false}));
 }else if(item.type==='sticker'){
  const art=Object.values(stickerAssets).find(icons=>icons[item.sticker])?.[item.sticker];
  if(art)decodedImage('data:image/png;base64,'+art.png).then(image=>{
   if(group.getLayer()&&group.getChildren().length===1)group.add(new Konva.Image({x,y,width:w,height:h,image,listening:false}));
  }).catch(()=>{});
 }else if(item.type==='image'&&item.image){
  const visual=new Konva.Image({x,y,width:w,height:h,listening:false});
  const background=new Konva.Rect({x,y,width:w,height:h,fill:'white',listening:false});
  if(item.mask&&!item.transparent)group.add(background);
  const show=picture=>{
   if(!visual.getLayer())return;
   if(item.image_fit){
    const ratio=Math.min(w/picture.width,h/picture.height,item.image_fit==='original'?1:Infinity);
    const width=Math.max(1,Math.round(picture.width*ratio)),height=Math.max(1,Math.round(picture.height*ratio));
    const frame={x:x+Math.floor((w-width)/2),y:y+Math.floor((h-height)/2),width,height};
    visual.setAttrs(frame);background.setAttrs(frame);
   }
   visual.image(picture);
  };
  const preview=studioSources.get(studioPhotoKey(item))?.preview;
  if(item.mask&&!preview){
   photoCanvas(item).then(show).catch(()=>{});
  }else{
   const image=new Image();
   image.onload=()=>show(image);
   image.src='data:image/png;base64,'+(preview||item.image);
  }
  group.add(visual);
 }else if(item.type==='stamp')stampStudioVisual(group,item);
 else if(item.type==='text'||barcodeTypes.has(item.type)){
  const bar=barcodeTypes.has(item.type);
  if(item.opaque||item.inverse||bar&&!item.transparent)group.add(new Konva.Rect({x,y,width:w,height:h,
   fill:item.inverse?'black':'white',listening:false}));
  group.add(new Konva.Text({x:x+3,y:y+3,width:Math.max(1,w-6),height:Math.max(1,h-6),
   text:bar?(item.text?studioTypes[item.type]+'…':'Enter '+studioTypes[item.type]+' content'):item.text,
   fontFamily:bar?'sans-serif':studioFamilies[item.font],letterSpacing:item.letter_spacing||0,
   fontSize:bar?14:item.size,fontStyle:[item.italic?'italic':'',item.bold||item.font==='headline'?'bold':''].filter(Boolean).join(' ')||'normal',
   align:item.align||'left',fill:item.inverse||item.white_text?'white':'black',listening:false}));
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
  if(!$('#studio-multi').checked)selectStudio(item.id,e.evt.shiftKey,e.evt.altKey,true);
 });
 group.on('click tap',e=>{
  if(!$('#studio-multi').checked)return;
  e.cancelBubble=true;
  selectStudio(item.id,true);
 });
 group.on('dragstart',e=>{
  if($('#studio-multi').checked&&!studioSelection.has(item.id))selectStudio(item.id,true);
  const pointer=studioPointer(e.evt);
  const grab=studioPress?.node===group?studioPress.grab:studioGrab(group,pointer);
  studioDrag={node:group,item,pointer,grab,length:studioLength(),lastPosition:{x:item.x,y:item.y},previousFrame:null};
 });
 group.on('dragmove',e=>{
  if(studioDrag?.node!==group)return;
  studioDrag.pointer=studioPointer(e.evt);
  updateStudioDrag();
  queueStudioEdgeFrame();
 });
 group.on('dragend',()=>{
  finishStudioDrag(group,item.id);
 });
 group.on('transformstart',()=>{studioResizeLength=studioLength()});
 if(item.type==='stamp')group.on('transform',()=>stampStudioVisual(group,item));
 group.on('transformend',()=>{studioResizeLength=undefined;if(studioTransformer.nodes().length===1)finishStudioTransform(group,item.id)});
 return group;
}
function studioPointer(event){
 const point=event.touches?.[0]??event.changedTouches?.[0]??event;
 return {x:point.clientX,y:point.clientY,bypass:Boolean(event.altKey)};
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
function snapAxes(length,id){
 const h=length||studioStartingPaper;
 const x=[0,artwork.width/2,artwork.width], y=[0,h/2,h];
 for(const item of artwork.objects){
  if(item.id===id||item.hidden||studioSelection.has(id)&&studioSelection.has(item.id))continue;
  const box=boxFor(item);
  x.push(box.left,item.x,box.right);y.push(box.top,item.y,box.bottom);
 }
 return {x,y};
}
function axisSnap(values,targets,threshold){
 let match;
 if(studioOptions.align)for(const origin of values)for(const target of targets){
  const delta=target-origin;
  if(Math.abs(delta)<=threshold&&(!match||Math.abs(delta)<Math.abs(match.delta)))match={delta,target};
 }
 if(!match&&studioOptions.snap){
  const origin=values[0],target=Math.round(origin/8)*8;
  if(Math.abs(target-origin)<=threshold)match={delta:target-origin,target};
 }
 return match;
}
function snapMove(item,length,bypass){
 if(bypass||!studioOptions.align&&!studioOptions.snap)return {item,guides:{}};
 const axes=snapAxes(length,item.id),box=boxFor(item),threshold=7/studioStage.scaleX();
 const x=axisSnap([item.x,box.left,box.right],axes.x,threshold);
 const y=axisSnap([item.y,box.top,box.bottom],axes.y,threshold);
 return {item:{...item,x:item.x+(x?.delta||0),y:item.y+(y?.delta||0)},guides:{x:x?.target,y:y?.target}};
}
function snapResize(_old,absolute,event){
 const name=studioTransformer.getActiveAnchor(),item=activeObject();
 if(!item||!name||name==='rotater'||event?.altKey||!studioOptions.align&&!studioOptions.snap){drawStudioGuides();return absolute}
 const transform=studioStage.getAbsoluteTransform(),inverse=transform.copy().invert();
 let point=inverse.point(absolute);
 const axes=snapAxes(studioResizeLength??studioLength(),item.id),threshold=7/studioStage.scaleX();
 const [vertical,horizontal]=name.split('-');
 const opposite={top:'bottom',bottom:'top',left:'right',right:'left',middle:'middle',center:'center'};
 const corner=vertical!=='middle'&&horizontal!=='center';
 const constrained=!corner||studioTransformer.keepRatio()||event?.shiftKey;
 if(constrained){
  const pivot=inverse.point(studioTransformer.findOne('.'+opposite[vertical]+'-'+opposite[horizontal]).getAbsolutePosition());
  const anchor=inverse.point(studioTransformer.findOne('.'+name).getAbsolutePosition());
  const dx=anchor.x-pivot.x,dy=anchor.y-pivot.y,length=Math.hypot(dx,dy);
  if(!length){drawStudioGuides();return absolute}
  const ux=dx/length,uy=dy/length,along=(point.x-pivot.x)*ux+(point.y-pivot.y)*uy;
  point={x:pivot.x+along*ux,y:pivot.y+along*uy};
  const x=Math.abs(ux)>.01?axisSnap([point.x],axes.x,threshold):null;
  const y=Math.abs(uy)>.01?axisSnap([point.y],axes.y,threshold):null;
  const alongX=x?x.delta/ux:Infinity,alongY=y?y.delta/uy:Infinity;
  const useX=Math.abs(alongX)<=Math.abs(alongY),delta=useX?alongX:alongY;
  if(Math.abs(delta)>threshold){drawStudioGuides();return absolute}
  drawStudioGuides(null,{x:useX?x.target:undefined,y:useX?undefined:y.target});
  return transform.point({x:point.x+delta*ux,y:point.y+delta*uy});
 }
 const x=axisSnap([point.x],axes.x,threshold),y=axisSnap([point.y],axes.y,threshold);
 drawStudioGuides(null,{x:x?.target,y:y?.target});
 return transform.point({x:point.x+(x?.delta||0),y:point.y+(y?.delta||0)});
}
function updateStudioDrag(){
 const {node,item,pointer,grab,length}=studioDrag;
 const rect=$('#studio-paper').getBoundingClientRect(),scale=studioStage.scaleY();
 const raw={...item,x:(pointer.x-rect.left)/scale-grab.x,y:(pointer.y-rect.top)/scale-grab.y};
 const snapped=snapMove(raw,length,pointer.bypass);
 const candidate=selectedLayers({movable:true}).length>1?snapped.item:place(snapped.item,item)||place(raw,item);
 if(candidate)studioDrag.lastPosition={x:candidate.x,y:candidate.y};
 node.position(studioDrag.lastPosition);
 dragSelectedPeers();
 const guides=candidate&&Math.abs(candidate.x-snapped.item.x)<.01&&Math.abs(candidate.y-snapped.item.y)<.01?snapped.guides:{};
 drawStudioGuides(node,guides);
 sizeStudio();
}
function edgeSpeed(value,start,end){
 if(value<start||value>end||end<=start)return 0;
 const zone=Math.min(34,(end-start)/3);
 const fraction=Math.max(0,(value-end+zone)/zone)-Math.max(0,(start+zone-value)/zone);
 return Math.sign(fraction)*Math.abs(fraction)**1.3*900;
}
function queueStudioEdgeFrame(){
 if(!studioEdgeFrame)studioEdgeFrame=requestAnimationFrame(scrollStudioDrag);
}
function scrollStudioDrag(now){
 studioEdgeFrame=0;
 if(!studioDrag?.node.isDragging()||!studioOptions.autoscroll)return;
 const viewport=$('#studio-scroll'),rect=viewport.getBoundingClientRect();
 const {pointer}=studioDrag;
 const left=Math.max(0,rect.left),top=Math.max(0,rect.top);
 const right=Math.min(window.innerWidth,rect.left+viewport.clientWidth);
 const bottom=Math.min(window.innerHeight,rect.top+viewport.clientHeight);
 const inside=pointer.x>=left&&pointer.x<=right&&pointer.y>=top&&pointer.y<=bottom;
 const vx=inside?edgeSpeed(pointer.x,left,right):0,vy=inside?edgeSpeed(pointer.y,top,bottom):0;
 if(!vx&&!vy){studioDrag.previousFrame=null;return}
 const seconds=studioDrag.previousFrame===null?1/60:Math.min(.04,(now-studioDrag.previousFrame)/1000);
 studioDrag.previousFrame=now;
 const oldTop=viewport.scrollTop,oldLeft=viewport.scrollLeft;
 viewport.scrollBy(vx*seconds,vy*seconds);
 if(viewport.scrollTop!==oldTop||viewport.scrollLeft!==oldLeft){
  scrollStudioCanvas();
  updateStudioDrag();
 }
 queueStudioEdgeFrame();
}
function codeResize(item,width){
 if(!item.compact)return {w:width,h:width};
 const modules=studioQrSizes[item.id]||item.w/item.module;
 const module=limit(Math.round(width/modules),2,8);
 return {w:modules*module,h:modules*module,module};
}
function finishStudioTransform(node,id){
 const old=artwork.objects.find(item=>item.id===id);
 if(!old||old.locked)return;
 const matrix=barcodeTypes.has(old.type)&&!linearTypes.has(old.type);
 const width=Math.max(1,Math.round(old.w*Math.abs(node.scaleX())));
 const height=matrix?width:Math.max(1,Math.round(old.h*Math.abs(node.scaleY())));
 let angle=Math.round(node.rotation());
 if(barcodeTypes.has(old.type))angle=Math.round(angle/90)*90;
 const size=matrix&&width!==old.w?codeResize(old,width):{w:width,h:height};
 const result=place({...old,x:node.x(),y:node.y(),...size,rotation:(angle%360+360)%360},old);
 if(!result){renderStudio(true);return notice('This change exceeds the workspace or layer size limit, or overlaps another layer.',true)}
 if(JSON.stringify(old)===JSON.stringify(result)){renderStudio(false);return}
 if(old.type==='stamp'&&(width!==old.w||height!==old.h))studioTiles.delete(id);
 commitStudio({...artwork,objects:artwork.objects.map(item=>item.id===id?result:item)},id);
}
function attachStudioHandles(){
 if(!studioTransformer)return;
 const item=activeObject();
 const items=selectedLayers({movable:true}),hasCode=items.some(layer=>barcodeTypes.has(layer.type));
 const nodes=items.map(layer=>studioNodes.get(layer.id)).filter(Boolean),attached=studioTransformer.nodes();
 if(nodes.length!==attached.length||nodes.some((node,index)=>node!==attached[index]))studioTransformer.nodes(nodes);
 studioTransformer.enabledAnchors(hasCode&&items.length>1?['top-left','top-right','bottom-left','bottom-right']:
  ['top-left','top-center','top-right','middle-left','middle-right','bottom-left','bottom-center','bottom-right']);
 studioTransformer.keepRatio(items.length>1&&hasCode||Boolean(item&&(item.type==='image'||barcodeTypes.has(item.type)&&!linearTypes.has(item.type))));
 studioTransformer.rotationSnaps(item&&barcodeTypes.has(item.type)?[0,90,180,270]:[0,90,180,270]);
 studioTransformer.rotationSnapTolerance(hasCode?45:5);
 studioTransformer.forceUpdate();
 studioTransformer.moveToTop();
}
function drawStudioGuides(node,snaps={}){
 studioGuide.destroyChildren();
 const x=snaps.x??(studioOptions.guides?node?.x():undefined),y=snaps.y??(studioOptions.guides?node?.y():undefined);
 const scale=studioStage.scaleX(),offset=studioStage.position();
 const left=-offset.x/scale,top=-offset.y/scale,right=left+studioStage.width()/scale,bottom=top+studioStage.height()/scale;
 const style={dash:[5/scale,5/scale],stroke:'#007e94',strokeWidth:1/scale};
 if(x!==undefined)studioGuide.add(new Konva.Line({...style,points:[x,top,x,bottom]}));
 if(y!==undefined)studioGuide.add(new Konva.Line({...style,points:[left,y,right,y]}));
}
function scrollStudioCanvas(){
 if(!studioStage||!studioView||studioClean)return;
 const viewport=$('#studio-scroll'),stage=$('#studio-stage');
 const x=viewport.scrollLeft,y=viewport.scrollTop;
 stage.style.left=x+'px';stage.style.top=y+'px';
 studioStage.position({x:studioView.origin-x,y:studioView.origin-y});
}
function paperStatus(length){
 const max=studioLimits.max_height_dots;
 $('#studio-size').textContent=artwork.width+' dots wide · '+paperMm(length)+' mm · Max '+paperMm(max)+' mm';
 $('#studio-consumption').textContent=estimatePaper(length,Number($('#studio-copies').value)||1);
 const warning=$('#studio-length-warning');
 const text=length>=max?'Maximum print length reached.':length>=max*.9?'Approaching the maximum print length.':'';
 if(warning.textContent!==text){warning.textContent=text;warning.hidden=!text}
 $('#studio-extend').disabled=length>=max;
}
function sizeStudio(){
 if(!studioStage)return;
 const viewport=$('#studio-scroll');
 if(!viewport.clientWidth)return;
 const moving=studioDrag&&{...studioDrag.item,...studioDrag.lastPosition};
 const items=moving?artwork.objects.map(item=>item.id===moving.id?moving:item):artwork.objects;
 const printLength=artwork.automaticLength?Math.max(artwork.length,studioContentLength(items),items.length?1:0):artwork.length;
 paperStatus(printLength);
 if(studioClean){sizeStudioRaster();return}

 const base=studioOptions.focusBase??Math.min(1.35,(viewport.clientWidth-72)/artwork.width);
 const scale=Math.max(.1,base*studioOptions.zoom);
 // Fix the paper origin in world space. Negative coordinates and long paper
 // use the same virtual workspace, whose canvas is only the viewport's size.
 const margin=studioLimits.workspace_overhang+Math.ceil(Math.hypot(studioLimits.max_layer_width,studioLimits.max_layer_height)/2);
 const origin=Math.ceil(margin*scale)+viewport.clientWidth;
 const sheet=$('#studio-sheet'),paper=$('#studio-paper');
 const previous=studioView;
 const updateLayout=!previous||previous.scale!==scale||previous.origin!==origin;
 if(updateLayout){
  const center=viewport.clientWidth/2;
  const world=previous?{x:(viewport.scrollLeft+center-previous.origin)/previous.scale,
   y:(viewport.scrollTop-previous.origin)/previous.scale}:null;
  studioView={origin,scale};
  sheet.style.width=Math.ceil(origin+(512+margin)*scale+viewport.clientWidth)+'px';
  sheet.style.height=Math.ceil(origin+(studioLimits.max_height_dots+margin)*scale+viewport.clientHeight)+'px';
  paper.style.left=origin+'px';paper.style.top=origin+'px';paper.style.width=artwork.width*scale+'px';
  studioStage.scale({x:scale,y:scale});
  if(world)viewport.scrollTo(origin+world.x*scale-center,origin+world.y*scale);
  else centerStudioPaper();
 }
 paper.style.width=artwork.width*scale+'px';
 paper.style.height=Math.ceil((printLength||studioStartingPaper)*scale)+'px';
 if(studioStage.width()!==viewport.clientWidth||studioStage.height()!==viewport.clientHeight)
  studioStage.size({width:viewport.clientWidth,height:viewport.clientHeight});
 scrollStudioCanvas();
 $('#studio-paper-end').hidden=printLength===0;
}
function centerStudioPaper(){
 if(!studioView||studioClean)return;
 const viewport=$('#studio-scroll'),{origin,scale}=studioView;
 viewport.scrollTo(origin+(artwork.width*scale-viewport.clientWidth)/2,origin-36);
 scrollStudioCanvas();
}
function sizeStudioRaster(){
 const viewport=$('#studio-scroll'),img=$('#studio-thermal');
 if(!img.naturalWidth||!img.naturalHeight)return;
 const scale=rasterZoom(img.naturalWidth,img.naturalHeight,viewport.clientWidth-24,viewport.clientHeight-24,$('#studio-raster-zoom').value);
 img.style.width=img.naturalWidth*scale+'px';
}
function renderStudio(panel=true){
 if(!studioStage)return;
 sizeStudio();
 studioGuide.destroyChildren();
 studioTransformer.nodes([]);
 for(const node of studioNodes.values())node.destroy();
 studioNodes.clear();
 for(const item of artwork.objects){
  if(!item.hidden){const group=studioNode(item);studioNodes.set(item.id,group);studioLayer.add(group)}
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
 const item=activeObject();
 if(item?.type==='qr')studioBarcodeStatus(item);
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
  const prefetched=restoredStudioPreview?.version===version?restoredStudioPreview:null;
  restoredStudioPreview=null;
  const data=prefetched?.data??await api('/api/studio/preview','POST',{design:artwork});
  if(studioEpoch!==version)return;
  const image=prefetched?.image??await decodedImage('data:image/png;base64,'+data.image);
  if(studioEpoch!==version)return;
  const tiles=Object.entries(data.tiles).map(async ([key,value])=>[key,await decodedImage('data:image/png;base64,'+value)]);
  const ready=await Promise.allSettled(tiles);
  if(studioEpoch!==version)return;
  studioTiles=new Map(ready.filter(result=>result.status==='fulfilled').map(result=>result.value));
  studioQrSizes=data.qr_sizes||{};
  studioQrDecoded=data.qr_decoded||{};
  studioWarnings=data.warnings||{};studioCapacities=data.capacities||{};
  const thermal=$('#studio-thermal');
  thermal.src=image.src;
  if(studioClean)sizeStudioRaster();
  previewAt=version;
  const count=Object.keys(studioWarnings).length;
  $('#studio-render').textContent=ready.some(result=>result.status==='rejected')?
   'Thermal preview ready · some editing thumbnails could not load':
   count?count+(count===1?' layer needs attention':' layers need attention'):'Thermal preview ready';
  // Keep the actively dragged node and its handles until the gesture ends.
  if(!Konva.isDragging()&&!studioTransformer.isTransforming()){
   let resized=false;
   artwork={...artwork,objects:artwork.objects.map(item=>{
    const size=studioQrSizes[item.id]*item.module;
    if(!item.compact||!size||item.w===size)return item;
    resized=true;return {...item,w:size,h:size};
   })};
   if(resized){
    renderStudio(false);
    for(const key of ['w','h']){
     const control=$('#studio-properties [data-property='+key+']');
     if(control&&activeObject()?.compact&&document.activeElement!==control)control.value=activeObject()[key];
    }
   }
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
 $('#studio-edit-zoom').hidden=studioClean;
 $('#studio-preview-zoom').hidden=!studioClean;
 $('#studio-home').hidden=studioClean;
 if(studioClean){
  studioEditScroll={left:viewport.scrollLeft,top:viewport.scrollTop};
  $('#studio-sheet').hidden=true;
  $('#studio-raster').hidden=false;
  viewport.scrollTo(0,0);
 }else{
  $('#studio-sheet').hidden=false;
  $('#studio-raster').hidden=true;
  viewport.scrollTo(studioEditScroll);
 }
 $('#studio-empty').hidden=Boolean(artwork.objects.length)||studioClean;
 sizeStudio();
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
 const row={...stored,...(item&&photoFields(item)),image_fit:item?.image_fit,fullWidth:stored?.fullWidth??Boolean(item)};
 const resized=stored&&(stored.width!==item.w||stored.height!==item.h);
 const frame=item&&(file||item.image_fit||resized)?{w:item.w,h:item.h}:null;
 insertingPhoto=true;
 return openImageEditor(row,file,result=>{
  const photo={...photoFields(result),transparent:result.remove_white||(item?.transparent??Boolean(result.mask))};
  const key=studioPhotoKey(photo);
  if(id){
   const live=artwork.objects.find(obj=>obj.id===id);
   if(live){
    studioSources.set(key,result);studioTiles.delete(id);
    studioChange(live,{...photo,white_tolerance:result.white_tolerance,remove_white:result.remove_white,image_fit:result.image_fit});
   }
  }else{
   studioSources.set(key,result);
   const added=studioNew('image',{...photo,w:result.width,h:result.height});
   if(!added)studioSources.delete(key);
  }
 },{studio:true,frame}).finally(()=>{insertingPhoto=false});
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
  for(const key of ['size','spacing','module','aztec_ecc','weight','dither_threshold','outline','letter_spacing'])if(Number.isInteger(source[key]))item[key]=source[key];
  for(const key of ['bold','underline','inverse','opaque','filled','hri','transparent','logo','glyph_rotate','remove_white','compact','border','locked','hidden','italic','white_text'])if(typeof source[key]==='boolean')item[key]=source[key];
  for(const [key,allowed] of [['font',Object.keys(studioFonts)],['align',['left','center','right']],['ecc',['L','M','Q','H']],
   ['image_fit',['contain','original']],['dither',Object.keys(ditherHelp)]])
   if(allowed.includes(source[key]))item[key]=source[key];
  if(typeof source.name==='string')item.name=source.name.slice(0,48);
  if(source.group!==undefined){
   if(typeof source.group!=='string'||!/^[A-Za-z0-9_-]{1,40}$/.test(source.group))throw Error('Invalid group ID');
   item.group=source.group;
  }
  if(item.type==='sticker'){
   if(typeof source.sticker!=='string'||source.sticker.length>40)throw Error('Invalid sticker');
   item.sticker=source.sticker;
  }
  if(item.type==='drawing'){
   const {source_w,source_h,strokes}=source;
   if(!Number.isInteger(source_w)||!Number.isInteger(source_h)||source_w<1||source_h<1||source_w>4096||source_h>6000||source_w*source_h>1000000||
      !Array.isArray(strokes)||!strokes.length||strokes.length>256||
      strokes.some(stroke=>!stroke||!['black','white','erase'].includes(stroke.mode)||!Number.isInteger(stroke.weight)||
       stroke.weight<1||stroke.weight>48||!Array.isArray(stroke.points)||stroke.points.length<2||stroke.points.length%2||
       stroke.points.some((value,i)=>!Number.isInteger(value)||value<0||value>=(i%2?source_h:source_w)))||
      strokes.reduce((n,stroke)=>n+stroke.points.length,0)>10000)throw Error('Invalid drawing layer');
   Object.assign(item,{source_w,source_h,strokes});
  }
  if(typeof source.text==='string'&&source.text.length<=2953)item.text=source.text;
  for(const [key,cap] of [['image',131072],['mask',Math.floor((3*512*1024+16*1024)*4/3)]]){
   const value=source[key];
   if(value===undefined||value==='')continue;
   if(typeof value!=='string'||value.length>cap||!/^[A-Za-z0-9+/]+={0,2}$/.test(value))throw Error('Invalid embedded PNG.');
   item[key]=value;
  }
  if(item.type==='image'&&!item.image)throw Error('A photo layer is missing its processed artwork.');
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
function loadStudioDesign(design, preview=null){
 const doc=checkedDesign(design);
 $('#studio-thermal').removeAttribute('src');
 studioTiles.clear();studioWarnings={};studioCapacities={};
 studioQrSizes={};studioQrDecoded={};
 commitStudio(doc,null);
 if(preview)restoredStudioPreview={...preview,version:studioEpoch};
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
  if($('#studio-tool').value!=='select')return;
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
   studioOptions.zoom=limit(zoom,.4,1.6);sizeStudio();
  }else if(pan&&a)$('#studio-scroll').scrollTo(pan.left+pan.x-a.clientX,pan.top+pan.y-a.clientY);
 });
 studioStage.on('touchend touchcancel',()=>{pinch=null;pan=null});
}

function initStudio(){
 artwork=studioBlank();
 studioStage=new Konva.Stage({container:'studio-stage',width:320,height:300});
 studioLayer=new Konva.Layer({imageSmoothingEnabled:false});
 studioGuide=new Konva.Layer({listening:false});
 Konva.dragButtons=[0];
 studioTransformer=new Konva.Transformer({flipEnabled:false,anchorSize:16,anchorFill:'#fff4db',anchorStroke:'#855314',
  borderStroke:'#b16125',rotateAnchorOffset:28,ignoreStroke:true,anchorDragBoundFunc:snapResize});
 studioStage.add(studioLayer,studioGuide);studioLayer.add(studioTransformer);
 studioTransformer.on('transformend',()=>{if(studioTransformer.nodes().length>1)queueMicrotask(finishMultiTransform)});
 studioStage.on('mousedown touchstart',e=>{if(e.target===studioStage&&e.evt.button!==1)selectStudio(null)});
 previewPositionTouch();
 const viewport=$('#studio-scroll');
 new ResizeObserver(()=>sizeStudio()).observe(viewport);
 viewport.addEventListener('scroll',scrollStudioCanvas,{passive:true});
 let pan=null;
 const stage=$('#studio-stage');
 stage.addEventListener('pointerdown',event=>{
  if(event.button!==1)return;
  event.preventDefault();stage.setPointerCapture(event.pointerId);
  pan={x:event.clientX,y:event.clientY,left:viewport.scrollLeft,top:viewport.scrollTop};
 });
 stage.addEventListener('pointermove',event=>{
  if(pan)viewport.scrollTo(pan.left+pan.x-event.clientX,pan.top+pan.y-event.clientY);
 });
 stage.addEventListener('lostpointercapture',()=>{pan=null});
 $('#studio-add-text').onclick=()=>studioNew('text');
 $('#studio-add-stamp').onclick=()=>studioNew('stamp');
 for(const id of ['#studio-add-code','#studio-add-shape'])$(id).onchange=e=>{
  if(e.target.value)studioNew(e.target.value);e.target.value='';
 };
 for(const id of ['#studio-upload','#studio-camera'])$(id).onchange=async e=>{const input=e.target,file=input.files[0];try{if(file)await editStudioPhoto(file)}finally{input.value=''}};
 $('#studio-clean').onclick=toggleStudioPreview;
 $('#studio-remove').onclick=removeStudio;
 $('#studio-duplicate').onclick=duplicateStudio;
 $('#studio-show-layer').onclick=()=>{if(activeObject())scrollToObject(activeObject())};
 $('#studio-rotate').onclick=rotationForSelection;
 $all('#studio-layer-actions [data-layer]').forEach(button=>button.onclick=()=>studioReorder(button.dataset.layer));
 for(const key of ['prevent','snap','guides','align','autoscroll'])$('#studio-'+key).onchange=e=>{
  studioOptions[key]=e.target.checked;
  if(key==='prevent'&&studioOptions[key])notice('Overlap prevention applies to future placement and movement.');
 };
 $('#studio-zoom').onchange=e=>{studioOptions.focusBase=undefined;studioOptions.zoom=Number(e.target.value);sizeStudio()};
 $('#studio-raster-zoom').onchange=sizeStudioRaster;
 $('#studio-thermal').onload=()=>{if(studioClean)sizeStudioRaster()};
 $('#studio-home').onclick=centerStudioPaper;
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
   const copies=confirmedCopies($('#studio-copies'),studioLength());
   if(!copies)return;
   const result=await api('/api/studio','POST',{design:artwork,copies,...printCredentials()});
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
  if(shortcut&&key==='a'){e.preventDefault();selectAllStudio();return}
  if(key==='escape'&&!$('#page-studio').classList.contains('studio-focus')){selectStudio(null);return}
  const item=activeObject();
  if(!item)return;
  if(shortcut&&key==='d'){e.preventDefault();duplicateStudio()}
  else if(key==='delete'){e.preventDefault();removeStudio()}
  else if(key.startsWith('arrow')){
   e.preventDefault();const step=e.shiftKey?8:1;
   nudgeStudio(key==='arrowright'?step:key==='arrowleft'?-step:0,key==='arrowdown'?step:key==='arrowup'?-step:0);
  }
 });
 updateStudioTemplates();showStudio();
}
