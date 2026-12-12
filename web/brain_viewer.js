/* Local, read-only NIfTI-1 viewer. No network, external libraries, or clinical orientation claims. */
(function(root,factory){
  const api=factory();
  if(typeof module==="object"&&module.exports)module.exports=api;
  else root.BrainViewer=api;
})(typeof globalThis==="object"?globalThis:this,function(){
  "use strict";
  const MAX_RAW=128*1024*1024,MAX_VOXELS=32*1024*1024;
  const types={2:[1,"getUint8"],4:[2,"getInt16"],8:[4,"getInt32"],16:[4,"getFloat32"],64:[8,"getFloat64"],256:[1,"getInt8"],512:[2,"getUint16"],768:[4,"getUint32"]};
  function parse(bytes){
    if(!(bytes instanceof Uint8Array)||bytes.byteLength<352||bytes.byteLength>MAX_RAW)throw Error("Неподдерживаемый размер NIfTI.");
    const dv=new DataView(bytes.buffer,bytes.byteOffset,bytes.byteLength);
    const le=dv.getInt32(0,true)===348;
    if(!le&&dv.getInt32(0,false)!==348)throw Error("Поддерживается только NIfTI-1.");
    if(bytes[344]!==110||bytes[345]!==43||bytes[346]!==49||bytes[347]!==0)throw Error("Требуется однофайловый NIfTI-1.");
    const rank=dv.getInt16(40,le),dims=Array.from({length:7},(_,i)=>dv.getInt16(42+i*2,le));
    if(rank<3||rank>7||dims.slice(0,3).some(n=>n<1||n>1024)||dims.slice(3,rank).some(n=>n!==1))throw Error("Поддерживается один трёхмерный том.");
    const shape=dims.slice(0,3),count=shape.reduce((a,b)=>a*b,1);
    const type=types[dv.getInt16(70,le)],offset=dv.getFloat32(108,le);
    if(!type||dv.getInt16(72,le)!==type[0]*8||!Number.isInteger(offset)||offset<352||count>MAX_VOXELS||offset+count*type[0]>bytes.byteLength)throw Error("Неподдерживаемый тип, размер или неполный том.");
    const spacing=[1,2,3].map(i=>Math.abs(dv.getFloat32(76+i*4,le)));
    const units=bytes[123]&7,unitScale=units===1?1000:units===2?1:units===3?.001:null;
    if(unitScale===null||spacing.some(n=>!Number.isFinite(n)||n<=0))throw Error("Неизвестная пространственная геометрия.");
    const slope=dv.getFloat32(112,le),inter=dv.getFloat32(116,le);
    const scale=slope===0?1:slope,shift=slope===0?0:inter;
    if(!Number.isFinite(scale)||!Number.isFinite(shift))throw Error("Некорректное масштабирование интенсивности.");
    const voxel=spacing.map(n=>n*unitScale);
    if(voxel.some(n=>!Number.isFinite(n)||n<.0001||n>10000))throw Error("Некорректный размер вокселя.");
    const value=(i,j,k)=>dv[type[1]](offset+(i+shape[0]*(j+shape[1]*k))*type[0],le)*scale+shift;
    const sample=[],stride=Math.max(1,Math.floor(count/50000));
    for(let n=0;n<count;n+=stride){const v=dv[type[1]](offset+n*type[0],le)*scale+shift;if(Number.isFinite(v)&&v!==0)sample.push(v);}
    sample.sort((a,b)=>a-b);
    const lo=sample.length?sample[Math.floor((sample.length-1)*.02)]:0,hi=sample.length?sample[Math.ceil((sample.length-1)*.98)]:1;
    const window=[lo,hi>lo?hi:lo+Math.max(1,Math.abs(lo)*.01)];
    if(!window.every(Number.isFinite)||!Number.isFinite(window[1]-window[0]))throw Error("Некорректный диапазон интенсивности.");
    return {shape,voxel,value,window};
  }
  async function decodeGzip(blob,signal){
    if(typeof DecompressionStream==="undefined")throw Error("Этот браузер не поддерживает локальную распаковку gzip.");
    const reader=blob.stream().pipeThrough(new DecompressionStream("gzip")).getReader(),chunks=[];
    let size=0;
    try{
      while(true){
        if(signal?.aborted)throw Error("Просмотр отменён.");
        const {done,value}=await reader.read();if(done)break;
        size+=value.byteLength;if(size>MAX_RAW)throw Error("Распакованный том превышает лимит 128 МиБ.");
        chunks.push(value);
      }
    }finally{await reader.cancel().catch(()=>{});}
    if(signal?.aborted)throw Error("Просмотр отменён.");
    const bytes=new Uint8Array(size);let offset=0;
    for(const c of chunks){bytes.set(c,offset);offset+=c.byteLength;}
    return parse(bytes);
  }
  const axes=[[1,2],[0,2],[0,1]];
  function slice(volume,axis,index,low,high){
    if(!Number.isInteger(axis)||axis<0||axis>2||!Number.isInteger(index)||index<0||index>=volume.shape[axis]||!Number.isFinite(low)||!Number.isFinite(high)||high<=low)throw Error("Некорректные параметры среза.");
    const [u,v]=axes[axis],width=volume.shape[u],height=volume.shape[v],rgba=new Uint8ClampedArray(width*height*4),p=[0,0,0];p[axis]=index;
    for(let y=0;y<height;y++)for(let x=0;x<width;x++){
      p[u]=x;p[v]=height-1-y;
      const val=volume.value(...p),gray=Number.isFinite(val)?Math.round(255*Math.max(0,Math.min(1,(val-low)/(high-low)))):0;
      const n=(x+y*width)*4;rgba[n]=rgba[n+1]=rgba[n+2]=gray;rgba[n+3]=255;
    }
    const ratio=width*volume.voxel[u]/(height*volume.voxel[v]);
    return {width,height,rgba,displayWidth:Math.max(1,Math.round(480*Math.min(1,ratio))),displayHeight:Math.max(1,Math.round(480*Math.min(1,1/ratio)))};
  }
  function mount(host,vol){
    const doc=host.ownerDocument,el=(tag,text)=>{const n=doc.createElement(tag);if(text!==undefined)n.textContent=text;return n;};
    host.append(el("p",vol.shape.join(" × ")+" вокс. · "+vol.voxel.map(v=>Number(v.toPrecision(5))).join(" × ")+" мм"));
    const warning=el("p","Срезы по трём осям воксельной сетки I/J/K, не анатомическая ориентация R/L/A/P/S/I. Масштаб с учётом шага вокселей; без пространственной регистрации и диагностического QC.");warning.className="muted";host.append(warning);
    const controls=el("div");controls.className="brain-window";
    const lowLabel=el("label","Нижний порог"),highLabel=el("label","Верхний порог");
    const low=el("input"),high=el("input");
    for(const n of [low,high]){n.type="number";n.step="any";}
    low.value=String(vol.window[0]);high.value=String(vol.window[1]);lowLabel.append(low);highLabel.append(high);
    const reset=el("button","Сбросить контраст");reset.type="button";controls.append(lowLabel,highLabel,reset);host.append(controls);
    const status=el("p");status.setAttribute("role","status");host.append(status);
    const grid=el("div");grid.className="brain-planes";host.append(grid);
    const planes=[];
    for(let axis=0;axis<3;axis++){
      const box=el("div");box.className="brain-plane";
      const title=el("strong","Ось "+"IJK"[axis]),label=el("label"),slider=el("input");
      slider.type="range";slider.min="0";slider.max=String(vol.shape[axis]-1);slider.value=String(Math.floor(vol.shape[axis]/2));slider.setAttribute("aria-label","Срез "+"IJK"[axis]);
      const count=el("span");label.append(count,slider);
      const canvas=el("canvas"),scratch=el("canvas");canvas.setAttribute("aria-label","Синтетическое МРТ, плоскость "+"IJK"[axis]);
      box.append(title,label,canvas);grid.append(box);
      const draw=()=>{
        const a=Number(low.value),b=Number(high.value);
        if(low.value===""||high.value===""||!Number.isFinite(a)||!Number.isFinite(b)||b<=a){status.textContent="Верхний порог должен быть больше нижнего.";return;}
        status.textContent="";
        const index=Number(slider.value),s=slice(vol,axis,index,a,b);
        count.textContent="Срез "+(index+1)+" / "+vol.shape[axis];
        scratch.width=s.width;scratch.height=s.height;
        const sc=scratch.getContext("2d");sc.putImageData(new ImageData(s.rgba,s.width,s.height),0,0);
        canvas.width=s.displayWidth;canvas.height=s.displayHeight;
        const ctx=canvas.getContext("2d");ctx.imageSmoothingEnabled=false;ctx.drawImage(scratch,0,0,canvas.width,canvas.height);
      };
      planes.push(draw);slider.addEventListener("input",draw);
      canvas.addEventListener("wheel",e=>{e.preventDefault();slider.value=String(Math.max(0,Math.min(vol.shape[axis]-1,Number(slider.value)+Math.sign(e.deltaY))));draw();},{passive:false});
    }
    const redraw=()=>planes.forEach(f=>f());low.addEventListener("change",redraw);high.addEventListener("change",redraw);reset.addEventListener("click",()=>{low.value=String(vol.window[0]);high.value=String(vol.window[1]);redraw();});redraw();
  }
  return {parse,decodeGzip,slice,mount};
});
