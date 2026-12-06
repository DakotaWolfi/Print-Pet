'use strict';

const itemTypes = {
 text:'Text', heading:'Heading', pair:'Label / value', total:'Total', columns:'Multi-column row', rule:'Text divider',
 blank:'Blank line', image:'Image', line:'Horizontal line', vertical:'Vertical line',
 frame:'Frame', separator:'Decorative separator', qr:'QR Code', code128:'Code 128',
 datamatrix:'DataMatrix', ean13:'EAN-13', aztec:'Aztec'
};
const textTypes = new Set(['text','heading','pair','total','columns']);
const shapeTypes = new Set(['line','vertical','frame','separator']);
const barcodeTypes = new Set(['qr','code128','datamatrix','ean13','aztec']);
const linearTypes = new Set(['code128','ean13']);

function optionList(values) {
 return Object.entries(values).map(([key,label])=>'<option value="'+key+'">'+label+'</option>').join('');
}

function rowField(name, label, control, group) {
 return '<label data-for="'+group+'">'+label+control.replace('%NAME%', name)+'</label>';
}

function numberControl(min, max) {
 return '<input data-item="%NAME%" type="number" min="'+min+'" max="'+max+'">';
}

const checkbox = '<input data-item="%NAME%" type="checkbox">';
const selectControl = values => '<select data-item="%NAME%">'+optionList(values)+'</select>';

function makeRow(item={type:'text'}) {
 const row=document.createElement('div');
 row.className='line-editor';
 row.innerHTML=
  '<div class="block-tools"><button type="button" class="secondary drag-block" aria-label="Drag to reorder block">↕ Reorder</button></div>'+
  '<div class="two">'+
   rowField('type','Element',selectControl(itemTypes),'all')+
   rowField('label','Label','<input data-item="%NAME%" maxlength="40">','pair')+
  '</div>'+
  rowField('text','Content','<input data-item="%NAME%" maxlength="2953">','content')+
  '<p data-for="barcode" class="barcode-feedback" aria-live="polite"></p>'+
  '<p data-for="datamatrix" class="small">Dense DataMatrix symbols may be difficult to scan on thermal paper. Consider using a QR code for better general smartphone compatibility.</p>'+
  '<div data-for="columns" class="field-grid"><label>First column<input data-cell maxlength="40"></label>'+
  '<label>Second column<input data-cell maxlength="40"></label><label>Third column (optional)<input data-cell maxlength="40"></label></div>'+
  '<div data-for="image" class="image-field"><label>Image file<input type="file" class="item-upload" accept="image/*,.heic,.heif,.tiff,.tif"></label>'+
  '<div class="controls"><button type="button" class="secondary edit-image">Edit image</button></div>'+
  '<img class="item-preview" alt="Thermal image preview" hidden></div>'+
  '<details><summary>Layout and style</summary><div class="field-grid">'+
   rowField('align','Alignment',selectControl({left:'Left',center:'Center',right:'Right'}),'align')+
   rowField('padding','Feed above / below (dots)',numberControl(0,80),'align')+
   rowField('size','Text scale',selectControl({1:'1×',2:'2×',3:'3×'}),'text')+
   rowField('spacing','Line spacing (dots)',numberControl(18,80),'text')+
   rowField('rotation','Text rotation',selectControl({normal:'Normal',90:'90° clockwise',180:'180°'}),'text')+
   rowField('pair_layout','Pair layout',selectControl({inline:'Inline',columns:'Two columns'}),'pair')+
   rowField('bold','Bold',checkbox,'text')+
   rowField('underline','Underline',checkbox,'text')+
   rowField('inverse','Inverse',checkbox,'text')+
   rowField('width','Shape width (%)',numberControl(5,100),'shape-width')+
   rowField('weight','Stroke (dots)',numberControl(1,8),'shape')+
   rowField('height','Shape height (dots)',numberControl(3,320),'shape')+
   rowField('height','Bar height (dots)',numberControl(20,160),'linear')+
   rowField('module','Module size (dots)',numberControl(2,8),'barcode')+
   rowField('ecc','QR error correction',selectControl({L:'L',M:'M',Q:'Q',H:'H'}),'qr')+
   rowField('aztec_ecc','Aztec error correction (%)',numberControl(5,95),'aztec')+
   rowField('hri','Print barcode text',checkbox,'linear')+
  '</div></details>'+
  '<div class="controls"><button class="secondary remove" type="button">Remove</button>'+
  '<button class="secondary up" type="button" aria-label="Move up">↑</button>'+
  '<button class="secondary down" type="button" aria-label="Move down">↓</button></div>';

 const type = row.querySelector('[data-item=type]');
 type.value = item.type;
 row.querySelectorAll('[data-cell]').forEach((field,index)=>field.value=item.cells?.[index]||'');
 const savedPhoto=typeof item.image==='string'&&item.image.length<=131072?item:{};
 Object.assign(row,photoFields(savedPhoto));
 row.fullWidth = item.full_width === true;
 row.resizeToFit = Boolean(row.image);
 function updateFields(initial={}) {
  const t = type.value;
  const linear = linearTypes.has(t);
  const show = new Set(['all',t]);
  if (textTypes.has(t)) show.add('text');
  if (shapeTypes.has(t)) {show.add('shape');if(t!=='vertical')show.add('shape-width')}
  if (barcodeTypes.has(t)) show.add('barcode');
  if (linear) show.add('linear');
  if (t==='total')show.add('pair');
  if ((show.has('text')&&t!=='columns')||show.has('barcode')) show.add('content');
  if (show.has('content')||show.has('shape')||t==='image') show.add('align');
  for (const field of row.querySelectorAll('[data-for]')) {
   field.hidden = !show.has(field.dataset.for);
   for (const control of field.querySelectorAll('input,select,button')) control.disabled = field.hidden;
  }
  row.querySelector('details').hidden = !show.has('align');
  const defaults = {text:'',label:t==='total'?'Total':'',align:t==='image'||show.has('barcode')?'center':'left',padding:0,
   size:1,spacing:30,rotation:'normal',pair_layout:'inline',width:100,weight:2,
   height:linear?56:(t==='frame'||t==='vertical'?48:12),module:linear?2:3,ecc:'M',aztec_ecc:23};
  for (const field of row.querySelectorAll('[data-item]:not([data-item=type])')) {
   const key = field.dataset.item;
   if (field.type==='checkbox') field.checked=initial[key]===true;
   else field.value=initial[key]??defaults[key]??'';
  }
  row.querySelector('.item-upload').value='';
  row.querySelector('[data-item=text]').maxLength=show.has('barcode')?({qr:2953,aztec:1914,datamatrix:1558,ean13:30,code128:253})[t]:160;
  updateRowImage(row);
 }
 type.onchange=()=>updateFields({text:row.querySelector('[data-item=text]').value,label:row.querySelector('[data-item=label]').value});
 row.querySelector('.item-upload').onchange=async e=>{
  const input=e.target,file=input.files[0];
  try{if(file)await openImageEditor(row,file)}finally{input.value=''}
 };
 row.querySelector('.edit-image').onclick=()=>openImageEditor(row);
 row.querySelector('.remove').onclick=()=>{row.remove();drawCustom()};
 row.querySelector('.up').onclick=()=>{
  if(row.previousElementSibling)row.parentNode.insertBefore(row,row.previousElementSibling);
  drawCustom();
 };
 row.querySelector('.down').onclick=()=>{
  if(row.nextElementSibling)row.parentNode.insertBefore(row.nextElementSibling,row);
  drawCustom();
 };
 $('#lines').appendChild(row);
 updateFields(item);
 return row;
}

function updateRowImage(row) {
 const image = row.querySelector('.item-preview');
 image.hidden = !row.image;
 if (row.image) image.src = 'data:image/png;base64,'+(row.preview||row.image);
 if(row.mask&&!row.preview&&!row.loadingPhoto){
  const key=row.image+row.mask;
  row.loadingPhoto=key;
  photoCanvas(row).then(canvas=>{
   if(row.image+row.mask!==key||row.preview)return;
   row.preview=canvas.toDataURL('image/png').split(',')[1];
   updateRowImage(row);
  }).catch(()=>{}).finally(()=>{if(row.loadingPhoto===key)row.loadingPhoto=null});
 }
 drawCustom();
}

function customData() {
 const d=Object.fromEntries(new FormData($('#custom')));
 delete d.copies;
 d.lines=[...$('#lines').children].map(row=>{
  const block={};
  for(const field of row.querySelectorAll('[data-item]')){
   if(field.closest('[data-for]').hidden && field.dataset.item!=='text' && field.dataset.item!=='label')continue;
   const key=field.dataset.item;
   block[key]=field.type==='checkbox'?field.checked:
    (field.type==='number'||key==='size')?Number(field.value):field.value;
  }
  if(block.type==='total'){block.type='pair';block.label=block.label||'Total';block.pair_layout='columns';block.bold=true}
  if(block.type==='columns'){
   block.cells=[...row.querySelectorAll('[data-cell]')].map(field=>field.value);
   if(!block.cells[2])block.cells.pop();
  }
  if(block.type==='image')Object.assign(block,photoFields(row),{full_width:row.fullWidth,resize_to_fit:row.resizeToFit});
  return block;
 });
 return d;
}

function decodedImage(src){
 return new Promise((resolve,reject)=>{
  const image=new Image();
  image.onload=()=>resolve(image);
  image.onerror=()=>reject(Error('The image preview could not be displayed.'));
  image.src=src;
 });
}

const imageDefaults={rotation:0,flip_x:false,flip_y:false,left:0,top:0,right:1,bottom:1,
 zoom:1,x:.5,y:.5,brightness:1,contrast:1,gamma:.75,threshold:128,dither:'diffusion',
 invert:false,auto_contrast:true,fit:'original',fill_height:320,align:'center',remove_white:false,white_tolerance:0};
const ditherHelp={diffusion:'Balanced tonal detail for most photos.',atkinson:'Higher contrast with cleaner highlights.',
 jarvis:'Spreads error farther for smoother gradients. Slower on large photos.',stucki:'Fine texture and gentle gradients. Slower on large photos.',
 burkes:'Smooth midtones with a shorter diffusion pattern.',sierra_lite:'Fast diffusion with a light texture.',
 ordered:'A regular repeating pattern with predictable texture.',none:'Solid black or white by threshold. Good for line art.'};

let editing=null;
let liveTimer;
let cropEditor;

function blobFromPng(encoded) {
 return new Blob([Uint8Array.from(atob(encoded),c=>c.charCodeAt(0))],{type:'image/png'});
}

function photoFields(asset){
 const fields={image:asset.image||'',mask:asset.mask||''};
 if(Number.isInteger(asset.white_tolerance))Object.assign(fields,{white_tolerance:asset.white_tolerance,remove_white:asset.remove_white===true});
 if(Object.hasOwn(ditherHelp,asset.dither))fields.dither=asset.dither;
 if(Number.isInteger(asset.dither_threshold))fields.dither_threshold=asset.dither_threshold;
 return fields;
}

async function photoCanvas(row, packed=false){
 const images=await Promise.allSettled([createImageBitmap(blobFromPng(row.image)),createImageBitmap(blobFromPng(row.mask))]);
 try{
  const [source,mask]=images.map(result=>{if(result.status==='rejected')throw result.reason;return result.value});
  if(source.width!==mask.width||source.height!==mask.height)throw Error('Invalid image mask size');
  const canvas=document.createElement('canvas');
  canvas.width=source.width;canvas.height=source.height;
  const context=canvas.getContext('2d',{willReadFrequently:true});
  context.drawImage(source,0,0);
  const data=context.getImageData(0,0,canvas.width,canvas.height);
  context.drawImage(mask,0,0);
  const alpha=context.getImageData(0,0,canvas.width,canvas.height).data;
  for(let i=0;i<alpha.length;i+=4){
   if(packed){data.data[i+1]=alpha[i+1];data.data[i+2]=alpha[i+2]}
   else data.data[i+3]=alpha[i];
  }
  context.putImageData(data,0,0);
  return canvas;
 }finally{for(const result of images)if(result.status==='fulfilled')result.value.close()}
}

async function imageSource(row) {
 if(row.source)return {blob:row.source,packed:row.packedSource};
 if(!row.image)return null;
 if(!row.mask)return {blob:blobFromPng(row.image),packed:false};
 const packed=Number.isInteger(row.white_tolerance),canvas=await photoCanvas(row,packed);
 // An opaque canvas tells the browser PNG encoder to store the three data channels as RGB.
 const blob=await new Promise(resolve=>canvas.toBlob(resolve,'image/png'));
 return {blob,packed};
}

async function openImageEditor(row,replacement,onApply,{studio=false,frame=null}={}) {
 const dialog=$('#image-editor');
 if(dialog.open)return;
 let asset;
 try{asset=replacement?{blob:replacement,packed:false}:await imageSource(row)}
 catch{return notice('This image could not be read. Choose a replacement image.',true)}
 if(!asset?.blob)return notice('Choose an image file to edit',true);
 let {blob:source,packed:packedSource}=asset;
 if(!source.size)return notice('The selected photo is empty or unavailable. Choose a locally saved photo.',true);
 if(source.size>256*1024*1024)return notice('Photo exceeds the 256 MiB intake safety limit.',true);
 // Materialize Android content-provider files before delayed preview requests.
 // A memory-backed Blob no longer depends on the gallery's temporary URI.
 if(replacement){
  notice('The wolf is preparing your photo…');
  try{
   const bytes=await new Promise((resolve,reject)=>{
    const reader=new FileReader();
    reader.onload=()=>resolve(reader.result);
    reader.onerror=()=>reject(reader.error||Error('File read failed'));
    reader.onabort=()=>reject(Error('File read cancelled'));
    reader.readAsArrayBuffer(source);
   });
   if(!bytes||bytes.byteLength!==source.size)throw Error('Incomplete file read');
   source=new Blob([bytes],{type:source.type||'application/octet-stream'});
  }catch(error){return notice('Photo read failed: '+(error.name||'Error')+' — '+error.message,true)}
 }
 const options={...imageDefaults};
 if(!replacement&&row.source)Object.assign(options,row.imageOptions);
 else if(!replacement&&row.image)Object.assign(options,{
  gamma:1,auto_contrast:false,dither:row.dither||'none',threshold:row.dither_threshold??128,fit:'original',full_width:Boolean(row.fullWidth),
  processed_source:true,
  remove_white:row.remove_white===true,white_tolerance:row.white_tolerance??0,
  align:row.querySelector?.('[data-item=align]')?.value||'center'});
 if(replacement&&frame)Object.assign(options,{dither:row.dither||options.dither,threshold:row.dither_threshold??128,remove_white:row.remove_white===true,
  white_tolerance:row.white_tolerance??0,full_width:true});
 if(frame&&!options.placement)options.placement=row.image_fit||'contain';
 const current={row,source,packedSource,studio,frame,options,original:{...options},past:[],future:[],version:0,onApply,finished:null,inFlight:false,needsNormalization:Boolean(replacement),normalizing:false};
 editing=current;
 $('#thermal-preview').hidden=true;
 $('#thermal-preview').removeAttribute('src');
 $('#image-preview-paper').scrollTo(0,0);
 $('#image-preview-paper').classList.remove('has-alpha');
 $('#crop-ratio').value='free';$('#crop-tool').value='box';cropEditor.ratio='free';cropEditor.setSource(null);
 $('#crop-hint').textContent='Preparing an editable view of this photo…';
 updateImageFields();dialog.showModal();
 // The station decodes selected files once for the first crop preview. This
 // keeps the phone from allocating a full-size bitmap and gives us the same
 // EXIF orientation as the printable raster even on the HTTP guest page.
 current.proxy=!packedSource;
 if(current.needsNormalization){
  await normalizeCurrentPhoto(current);
  return;
 }
 if(packedSource){
  try{
   const url=URL.createObjectURL(source);
   try{
    const bitmap=await decodedImage(url);
    if(editing!==current)return;
    cropEditor.setSource(bitmap,true);
   }finally{URL.revokeObjectURL(url)}
  }catch(error){
   if(editing!==current)return;
   $('#image-preview-status').textContent=error.message;
   $('#apply-image').disabled=true;
   return;
  }
 }
 scheduleImagePreview();
}

async function normalizeCurrentPhoto(current){
 if(editing!==current||current.normalizing||!current.needsNormalization)return;
 current.normalizing=true;
 const controller=new AbortController();
 current.controller=controller;
 const timeout=setTimeout(()=>controller.abort(),240000);
 $('#apply-image').disabled=true;
 $('#image-retry').hidden=true;
 $('#crop-hint').textContent='The wolf is preparing your photo…';
 $('#image-preview-status').textContent='Preparing your photo for thermal printing…';
 try{
  const response=await fetch('/api/image/normalize',{method:'POST',
   headers:{'Content-Type':'application/octet-stream'},body:current.source,signal:controller.signal});
  if(!response.ok)await responseData(response);
  const normalized=await response.blob();
  if(editing!==current)return;
  if(!normalized.size||normalized.size>Number(settings.max_image_upload_mib)*1024*1024)throw Error('Invalid prepared photo');
  current.source=normalized;
  current.needsNormalization=false;
  current.preparationNote=Number(response.headers.get('X-FMI-Source-Pixels'))>1000000?
   (response.headers.get('X-FMI-Photo-Scaled')==='1'?'Photo optimized for thermal printing. You can still crop and zoom.':'Photo ready for thermal printing.'): '';
  notice('');
  scheduleImagePreview();
 }catch(error){
  if(editing!==current)return;
  const message=error.name==='AbortError'?'Photo preparation timed out. Retry on the station network.':error.message;
  $('#crop-hint').textContent=message;
  $('#image-preview-status').textContent=message;
  $('#apply-image').disabled=true;
  $('#image-retry').hidden=false;
  notice(message,true);
 }finally{
  clearTimeout(timeout);
  current.normalizing=false;
 }
}

function updateImageFields() {
 const form=$('#image-options');
 for(const [key,value] of Object.entries(editing.options)){
  const field=form.elements[key];
  if(!field)continue;
  if(field.type==='checkbox')field.checked=value;else field.value=value;
 }
 $('#rotation-value').textContent=editing.options.rotation+'°';
 $('#image-placement-field').hidden=!editing.frame;
 form.elements.fit.closest('label').hidden=Boolean(editing.frame);
 $('#fill-height-field').hidden=Boolean(editing.frame)||editing.options.fit!=='fill';
 $('#dither-help').textContent=ditherHelp[editing.options.dither];
 $('#white-tolerance-field').hidden=!editing.options.remove_white;
 $('#white-tolerance-value').textContent=editing.options.white_tolerance;
 $('#image-undo').disabled=!editing.past.length;
 $('#image-redo').disabled=!editing.future.length;
}

function rememberImage(options){
 editing.past.push(options);
 if(editing.past.length>50)editing.past.shift();
 editing.future=[];
}

function changeImage(patch) {
 const next={...editing.options,...patch};
 if(JSON.stringify(editing.options)===JSON.stringify(next))return;
 rememberImage(editing.options);
 editing.options=next;
 updateImageFields();scheduleImagePreview();
}

function liveImageChange(patch){
 if(!editing.gestureStart)editing.gestureStart=editing.options;
 editing.options={...editing.options,...patch};
 updateImageFields();scheduleImagePreview();
}

function finishImageGesture(){
 if(!editing?.gestureStart)return;
 if(JSON.stringify(editing.gestureStart)!==JSON.stringify(editing.options))rememberImage(editing.gestureStart);
 editing.gestureStart=null;
 updateImageFields();
}

function imageHistory(from,to) {
 if(!editing[from].length)return;
 editing[to].push(editing.options);
 editing.options=editing[from].pop();
 updateImageFields();scheduleImagePreview();
}

function rotatePhoto(clockwise){
 const o=editing.options;
 changeImage(clockwise?{rotation:(o.rotation+90)%360,left:1-o.bottom,right:1-o.top,
  top:o.left,bottom:o.right,x:1-o.y,y:o.x}:{rotation:(o.rotation+270)%360,
  left:o.top,right:o.bottom,top:1-o.right,bottom:1-o.left,x:o.y,y:1-o.x});
}

function scheduleImagePreview() {
 const current=editing;
 current.version++;
 current.finished=null;
 if(current.needsNormalization)return;
 $('#apply-image').disabled=false;
 $('#image-preview-status').textContent='Updating thermal preview…';
 $('#image-retry').hidden=true;
 cropEditor.queue();
 clearTimeout(liveTimer);
 if(!current.inFlight)liveTimer=setTimeout(()=>requestThermalImage(current),160);
}

async function requestThermalImage(current){
 if(editing!==current||current.inFlight||current.needsNormalization)return;
 const version=current.version,options={...imageProcessingOptions(current),alpha:true,studio:current.studio,packed_source:Boolean(current.packedSource),
  source_proxy:Boolean(current.proxy)};
 const controller=new AbortController();
 current.controller=controller;current.inFlight=true;
 const timeout=setTimeout(()=>controller.abort(),35000);
 try{
  const response=await fetch('/api/image/prepare',{method:'POST',
   headers:{'Content-Type':'application/octet-stream','X-FMI-Image-Options':JSON.stringify(options)},
   body:current.source,signal:controller.signal});
  const data=await responseData(response);
  if(editing!==current)return;
  if(data.source_preview&&current.proxy){
   const proxy=await decodedImage('data:image/jpeg;base64,'+data.source_preview);
   if(editing===current&&current.proxy){current.proxy=false;cropEditor.setSource(proxy);$('#crop-hint').textContent=(current.preparationNote?current.preparationNote+' ':'')+'Drag the box or its corners to crop.'}
  }
  if(version!==current.version)return;
  if(!data.image||!data.preview||data.image.length>131072)throw Error('Missing thermal preview');
  const candidate=await decodedImage('data:image/png;base64,'+data.preview);
  if(editing!==current||version!==current.version)return;
  current.finished=data;
  const visual=$('#thermal-preview'),paper=printableWidth();
  visual.src=candidate.src;
  $('#image-preview-paper').classList.toggle('has-alpha',Boolean(data.mask));
  visual.hidden=false;
  alignPreview(visual,options.align);
  sizePhotoPreview(data.width,data.height);
  $('#image-preview-status').textContent=data.width+' × '+data.height+' dots on a '+paper+'-dot print area';
  $('#apply-image').textContent='Apply image';
  if(current.apply)applyCurrentImage();
 }catch(err){
  if(editing===current&&version===current.version){
   current.apply=false;
   $('#apply-image').textContent='Apply image';
   const message=err.name==='AbortError'?'Photo upload timed out. Check your connection to Print Pet and retry.':
    err instanceof TypeError?'Photo request failed: '+err.message+' (check connection and retry).':err.message;
   $('#image-preview-status').textContent=message;
   if(current.proxy&&!cropEditor.source)$('#crop-hint').textContent=message;
   $('#apply-image').disabled=true;
   $('#image-retry').hidden=false;
  }
 }finally{
  clearTimeout(timeout);current.inFlight=false;
  if(editing===current&&version!==current.version){
   clearTimeout(liveTimer);
   liveTimer=setTimeout(()=>requestThermalImage(current),160);
  }
 }
}

function imageProcessingOptions(current){
 const options={...current.options};
 if(current.frame){
  const {w,h}=current.frame;
  Object.assign(options,{frame_width:w,frame_height:h,full_width:true,fit:options.placement==='original'?'original':'fit'});
  if(options.placement==='fill')options.frame_ratio=w/h;
 }
 return options;
}

function rasterZoom(width,height,availableWidth,availableHeight,mode){
 if(mode==='dots'||mode==='2')return mode==='dots'?1:2;
 const fit=availableWidth/width;
 return mode==='view'?Math.min(fit,availableHeight/height):fit;
}

function sizePhotoPreview(width=editing?.finished?.width,height=editing?.finished?.height){
 if(!width||!height)return;
 const viewport=$('#image-preview-paper');
 const scale=rasterZoom(width,height,viewport.clientWidth,viewport.clientHeight,$('#image-preview-zoom').value);
 $('#thermal-preview').style.width=width*scale+'px';
}

function applyCurrentImage(){
 if(!editing||editing.needsNormalization)return;
 const {row,source,packedSource,options,finished,onApply}=editing;
 if(!finished){
  editing.apply=true;
  $('#apply-image').textContent='Applying when ready…';
  clearTimeout(liveTimer);
  requestThermalImage(editing);
  return;
 }
 const result={...photoFields(finished),preview:finished.preview,fullWidth:options.fit==='maximum'||Boolean(options.full_width),
  resizeToFit:false,source,packedSource,imageOptions:{...options},width:finished.width,height:finished.height,
  image_fit:editing.frame?(options.placement==='original'?'original':'contain'):undefined};
 if($('#flash').classList.contains('error'))notice('');
 if(onApply)onApply(result);
 else{
  Object.assign(row,result,{remove_white:result.remove_white,white_tolerance:result.white_tolerance});
  row.querySelector('[data-item=align]').value=options.align;
  updateRowImage(row);
  scheduleDraft('custom');
 }
 $('#image-editor').close();
}

function initImageEditor() {
 const dialog=$('#image-editor');
 cropEditor=new PhotoCrop($('#crop-canvas'),()=>editing&&imageProcessingOptions(editing),liveImageChange,changeImage);
 $('#image-preview-zoom').onchange=()=>sizePhotoPreview();
 new ResizeObserver(()=>sizePhotoPreview()).observe($('#image-preview-paper'));
 $('#crop-ratio').onchange=e=>cropEditor.preset(e.target.value);
 $('#crop-tool').onchange=e=>{
  if(e.target.value==='photo'&&editing.options.zoom===1)changeImage({zoom:1.25});
 };
 $('#image-options').onsubmit=e=>e.preventDefault();
 $('#image-options').oninput=e=>{
  const field=e.target;
  if(!field.name)return;
  if(field.type==='range')liveImageChange({[field.name]:Number(field.value)});
  else if(field.name==='flip_x'||field.name==='flip_y'){
   const o=editing.options,axis=field.name==='flip_x';
   changeImage(axis?{flip_x:field.checked,left:1-o.right,right:1-o.left,x:1-o.x}:
                    {flip_y:field.checked,top:1-o.bottom,bottom:1-o.top,y:1-o.y});
  }else if(field.name==='fit')changeImage({fit:field.value,full_width:false});
  else changeImage({[field.name]:field.type==='checkbox'?field.checked:
    field.type==='number'?Number(field.value):field.value});
 };
 $('#image-options').onchange=e=>{if(e.target.type==='range')finishImageGesture()};
 $('#rotate-left').onclick=()=>rotatePhoto(false);
 $('#rotate-right').onclick=()=>rotatePhoto(true);
 $('#image-undo').onclick=()=>imageHistory('past','future');
 $('#image-redo').onclick=()=>imageHistory('future','past');
 $('#image-reset').onclick=()=>{cropEditor.ratio='free';$('#crop-ratio').value='free';changeImage(editing.original)};
 $('#image-retry').onclick=()=>editing?.needsNormalization?normalizeCurrentPhoto(editing):scheduleImagePreview();
 $('#cancel-image').onclick=()=>dialog.close();
 $('#apply-image').onclick=applyCurrentImage;
 dialog.onclose=()=>{
  clearTimeout(liveTimer);
  editing?.controller?.abort();
  editing?.bitmap?.close();
  cropEditor.setSource(null);
  editing=null;
  $('#apply-image').textContent='Apply image';
 };
}

function printableWidth() {
 return Number(settings.print_area_dots)-Number(settings.print_margin_left);
}

function alignPreview(element,align) {
 element.style.marginLeft=align==='center'||align==='right'?'auto':'0';
 element.style.marginRight=align==='center'||align==='left'?'auto':'0';
}

const barcodeCache=new Map();
let barcodeTimer;
const $all=(selector)=>[...document.querySelectorAll(selector)];

function basicBarcodeMessage(item){
 const text=item.text||'';
 if(!text.trim())return 'Enter '+itemTypes[item.type]+' content';
 if(item.type==='ean13'){
  if(!/^[0-9]{12,13}$/.test(text))return 'EAN-13 needs 12 digits plus an optional check digit.';
  const check=(10-[...text.slice(0,12)].reduce((sum,d,i)=>sum+Number(d)*(i%2?3:1),0)%10)%10;
  if(text.length===13&&Number(text[12])!==check)return 'EAN-13 check digit should be '+check+'.';
 }
 if(!/^[ -~]+$/.test(text))return 'Use printable ASCII: letters, numbers, spaces and punctuation.';
 return '';
}

function barcodePreview(item, target, feedback, key){
 if(!barcodeCache.has(key)){
  if(barcodeCache.size>=50)barcodeCache.delete(barcodeCache.keys().next().value);
  barcodeCache.set(key,api('/api/barcode/preview','POST',item));
 }
 return barcodeCache.get(key).then(async data=>{
  const image=new Image();
  image.alt=itemTypes[item.type]+': '+item.text;
  image.src='data:image/png;base64,'+data.image;
  await image.decode();
  if(!target.isConnected||target.barcodeKey!==key)return;
  alignPreview(image,item.align);
  const quiet=(100*data.quiet/printableWidth())+'cqw';
  target.style.paddingInline=quiet;
  target.style.marginBlock=quiet;
  image.style.width=(100*data.width/(printableWidth()-2*data.quiet))+'%';
  target.replaceChildren(image);
  target.barcodeReady=key;
  feedback.classList.remove('error');
  feedback.textContent=item.text.length+' characters · '+data.bytes+' bytes'+
   (data.capacity!==null&&item.type!=='ean13'?' · '+Math.max(0,data.capacity-data.bytes)+' left':'');
 }).catch(err=>{
  if(target.isConnected&&target.barcodeKey===key){
   feedback.textContent=err.message;
   feedback.classList.add('error');
   if(!target.querySelector('img'))target.textContent='Code needs attention';
  }
  barcodeCache.delete(key);
 });
}

function downloadReceiptJson(data, filename){
 const blob=new Blob([JSON.stringify(data)],{type:'application/json'});
 const url=URL.createObjectURL(blob),link=document.createElement('a');
 link.href=url;link.download=filename;document.body.appendChild(link);link.click();link.remove();
 setTimeout(()=>URL.revokeObjectURL(url),1000);
}

function drawCustom() {
 const preview=$('#custom-preview');
 if(!preview)return;
 const d=customData(), width=printableWidth();
 $('#preview-width').textContent=width+' printable dots · 80 mm roll';
 preview.style.setProperty('--dot',(100/width)+'cqw');
 preview.style.marginLeft=(100*settings.print_margin_left/512)+'%';
 preview.style.width=(100*width/512)+'%';
 if(!preview.head){
  preview.head=document.createElement('div');preview.foot=document.createElement('div');
  preview.append(preview.head,preview.foot);
 }
 preview.head.textContent=[d.title||'',d.subtitle||'','--------------------------------'].filter(Boolean).join('\n');
 const rows=[...$('#lines').children],active=new Set(rows.map(row=>row.paperBlock));
 for(const block of [...preview.children]){
  if(block!==preview.head&&block!==preview.foot&&!active.has(block))block.remove();
 }
 const barcodeRequests=[];
 let previous=preview.head;
 for(const [index,item] of d.lines.entries()){
  const row=rows[index];
  if(!row.paperBlock){
   row.paperBlock=document.createElement('div');row.paperBlock.append(document.createElement('div'));
  }
  const block=row.paperBlock,content=block.firstChild;
  if(previous.nextSibling!==block)previous.after(block);
  previous=block;
  const key=JSON.stringify([width,item,row.preview||'']);
  const changed=block.paperKey!==key;
  block.paperKey=key;
  const barcode=barcodeTypes.has(item.type);
  if(!changed&&!barcode)continue;
  if(!barcode||!barcodeTypes.has(block.paperType)){
   content.replaceChildren();
   content.removeAttribute('style');content.className='';
   content.barcodeReady='';
  }
  block.paperType=item.type;
  block.style.paddingBlock=(100*(item.padding||0)/width)+'cqw';
  content.style.textAlign=item.align||'left';
  if(item.type==='image'&&item.image){
   const img=document.createElement('img');
   img.src='data:image/png;base64,'+($('#lines').children[index].preview||item.image);
   img.alt='Receipt image';
   const limit = item.full_width ? width : Math.min(width, Number(settings.image_width_dots));
   img.onload=()=>img.style.width=(100*Math.min(img.naturalWidth,limit)/width)+'%';
   alignPreview(img,item.align);
   content.append(img);
  }else if(shapeTypes.has(item.type)){
   const shape=document.createElement('div');
   shape.style.height=(100*item.height/width)+'cqw';
   shape.style.width=item.type==='vertical'?(100*item.weight/width)+'%':item.width+'%';
   const weight=(100*item.weight/width)+'cqw';
   alignPreview(shape,item.align);
   if(item.type==='frame')shape.style.border=weight+' solid black';
   else if(item.type==='vertical')shape.style.background='black';
   else shape.style.background='linear-gradient(black,black) center / 100% '+weight+' no-repeat';
   if(item.type==='separator')shape.style.background='repeating-linear-gradient(90deg,#000 0 '+weight+',transparent 0 calc(3 * '+weight+')) center / 100% '+weight+' no-repeat';
   content.append(shape);
  }else if(barcode){
   const feedback=row.querySelector('.barcode-feedback');
   const problem=basicBarcodeMessage(item);
   content.barcodeKey=key;
   if(content.barcodeReady!==key){
    if(!content.querySelector('img'))content.textContent=itemTypes[item.type];
    if(changed){
     const bytes=new TextEncoder().encode(item.text).length;
     feedback.textContent=problem||item.text.length+' characters · '+bytes+' bytes';
     feedback.classList.toggle('error',Boolean(problem));
    }
    if(!problem)barcodeRequests.push([item,content,feedback,key]);
   }
  }else{
   let text = item.type==='rule'?'--------------------------------':item.type==='blank'?'\u00a0':
    item.type==='pair'?item.label+': '+item.text:item.type==='heading'?item.text.toUpperCase():
    item.type==='image'?'Choose an image':item.text;
   if(textTypes.has(item.type)){
    content.style.fontSize=(100*20*item.size/width)+'cqw';
    content.style.lineHeight=(100*Math.max(item.spacing,24*item.size)/width)+'cqw';
    content.style.fontWeight=item.bold?'bold':'normal';
    content.style.textDecoration=item.underline?'underline':'none';
    if(item.inverse)content.classList.add('inverse');
    if(item.rotation==='180')content.style.transform='rotate(180deg)';
    if(item.type==='pair'&&item.pair_layout==='columns'){
     content.classList.add('pair-columns');
     for(const value of [item.label,item.text]){
      const span=document.createElement('span');span.textContent=value;content.append(span);
     }
     text=null;
    }else if(item.type==='columns'){
     content.classList.add('pair-columns');
     for(const value of item.cells){
      const span=document.createElement('span');span.textContent=value;content.append(span);
     }
     text=null;
    }else if(item.rotation==='90'){
     for(const char of text){
      const span=document.createElement('span');span.textContent=char===' '?'\u00a0':char;
      span.className='character-rotated';content.append(span);
     }
     text=null;
    }
   }
   if(text!==null)content.textContent=text;
  }
 }
 preview.foot.textContent='--------------------------------\n'+(d.footer||'');
 clearTimeout(barcodeTimer);
 barcodeTimer=setTimeout(async()=>{
  for(const [item,target,feedback,key] of barcodeRequests){
   if(!target.isConnected||target.barcodeKey!==key)continue;
   if(target.barcodeReady!==key)await barcodePreview(item,target,feedback,key);
  }
 },170);
}
