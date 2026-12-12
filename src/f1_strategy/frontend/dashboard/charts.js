const observers = new WeakMap();
export const colors = ["#78a7ff", "#ff6d68", "#6ed6bf", "#e7bb67"];
export const tyreColors = {SOFT: "#ff7771", MEDIUM: "#efc969", HARD: "#e5e9f8", INTERMEDIATE: "#7bdd9b", WET: "#729fff"};

function surface(canvas) {
  const scale = window.devicePixelRatio || 1;
  const w = canvas.clientWidth, h = canvas.clientHeight;
  const width = Math.round(w * scale), height = Math.round(h * scale);
  if (canvas.width !== width || canvas.height !== height) {
    canvas.width = width; canvas.height = height;
  }
  const ctx = canvas.getContext("2d");
  ctx.setTransform(scale, 0, 0, scale, 0, 0);
  ctx.clearRect(0, 0, w, h);
  return {ctx, w, h};
}

export function lineChart(canvas, series, options = {}) {
  const data = series.flatMap(({points}) => points).filter(([x, y]) => Number.isFinite(x) && Number.isFinite(y));
  if (!data.length) return false;
  const xs = data.map(([x]) => x), ys = data.map(([, y]) => y);
  const xMin = Math.min(...xs), xMax = Math.max(...xs);
  const low = Math.min(...ys), high = Math.max(...ys);
  const pad = (high - low || 1) * .07;
  const yMin = low - pad, yMax = high + pad;
  const draw = () => {
    const {ctx, w, h} = surface(canvas);
    const left = 51, top = 14, width = Math.max(10, w - 67), height = Math.max(10, h - 48);
    const project = ([x, y]) => [left + width * (x-xMin) / (xMax-xMin || 1), top + height * (yMax-y) / (yMax-yMin)];
    ctx.font = "11px system-ui";
    for (let i=0; i<=4; i++) {
      const row = top + height * i/4;
      ctx.strokeStyle = "#2c3243"; ctx.lineWidth = 1;
      ctx.beginPath(); ctx.moveTo(left, row); ctx.lineTo(left+width, row); ctx.stroke();
      ctx.fillStyle = "#9ca4bb"; ctx.textAlign = "right";
      ctx.fillText((yMax - (yMax-yMin)*i/4).toFixed(options.precision ?? 1), left-7, row+3);
      if (i<4) {
        ctx.textAlign = "center";
        ctx.fillText((xMin+(xMax-xMin)*i/4).toFixed(0), left+width*i/4, top+height+15);
      }
    }
    ctx.textAlign = "center"; ctx.fillText(options.xLabel || "Rennrunde", left+width/2, h-4);
    for (const {points, color} of series) {
      ctx.strokeStyle = color; ctx.fillStyle = color; ctx.lineWidth = 2;
      ctx.beginPath(); let have = false;
      for (const [x, y] of points) {
        if (!Number.isFinite(x) || !Number.isFinite(y)) { have = false; continue; }
        const [px, py] = project([x,y]);
        if (have) ctx.lineTo(px,py); else ctx.moveTo(px,py);
        have = true;
      }
      ctx.stroke();
      if (options.dots) {
        for (const point of points.filter(([, y]) => Number.isFinite(y))) {
          ctx.beginPath(); ctx.arc(...project(point), 2.2, 0, 2*Math.PI); ctx.fill();
        }
      }
    }
  };
  observers.get(canvas)?.disconnect();
  const observer = new ResizeObserver(draw);
  observers.set(canvas, observer);
  observer.observe(canvas);
  draw();
  return true;
}

export function releaseCharts(container) {
  for (const canvas of container.querySelectorAll("canvas")) observers.get(canvas)?.disconnect();
}

function interpolate(samples, cursor) {
  if (!samples?.length) return null;
  let lo=0, hi=samples.length;
  while (lo<hi) {
    const mid=(lo+hi)>>1;
    if (samples[mid][0] <= cursor) lo=mid+1; else hi=mid;
  }
  if (!lo || cursor-samples[lo-1][0]>1700) return null;
  const [a,x,y]=samples[lo-1];
  if (!samples[lo] || samples[lo][0]-a>1700) return [x,y];
  const [b,nx,ny]=samples[lo];
  const t=(cursor-a)/(b-a);
  return [x+(nx-x)*t,y+(ny-y)*t];
}

export function circuitChart(canvas, meta, cursor, block, selected) {
  const {ctx, w, h} = surface(canvas);
  const trace = meta.track.points;
  const xs=trace.map(p=>p[0]), ys=trace.map(p=>p[1]);
  const minX=Math.min(...xs), maxX=Math.max(...xs), minY=Math.min(...ys), maxY=Math.max(...ys);
  const factor=Math.min(w*.82/(maxX-minX||1),h*.80/(maxY-minY||1));
  const project=([x,y])=>[w/2+(x-(minX+maxX)/2)*factor,h/2-(y-(minY+maxY)/2)*factor];
  ctx.beginPath(); ctx.strokeStyle="#20283c"; ctx.lineWidth=1;
  for(let x=0;x<w;x+=30){ctx.moveTo(x,0);ctx.lineTo(x,h);}
  for(let y=0;y<h;y+=30){ctx.moveTo(0,y);ctx.lineTo(w,y);}
  ctx.stroke();
  ctx.beginPath();
  trace.forEach((point,index)=>{const [x,y]=project(point); if(index)ctx.lineTo(x,y);else ctx.moveTo(x,y);});
  ctx.closePath(); ctx.lineJoin="round";
  ctx.strokeStyle="#293855"; ctx.lineWidth=13; ctx.stroke();
  ctx.strokeStyle="#86a4dc"; ctx.lineWidth=2; ctx.stroke();
  const [fx,fy]=project(trace[0]);
  ctx.fillStyle="#d8e6ff"; ctx.fillRect(fx-2,fy-6,4,12);
  for(const driver of meta.drivers) {
    const pos=interpolate(block?.[driver.number],cursor);
    if(!pos)continue;
    const [x,y]=project(pos), focus=driver.driver_id===selected;
    ctx.beginPath(); ctx.arc(x,y,focus?6.5:3.6,0,Math.PI*2);
    ctx.fillStyle=/^[a-f0-9]{6}$/i.test(driver.colour||"")?"#"+driver.colour:"#adbbd7";ctx.fill();
    if(focus){
      ctx.strokeStyle="#ffffff";ctx.lineWidth=2;ctx.stroke();
      ctx.font="700 12px system-ui";ctx.strokeStyle="#10131d";ctx.lineWidth=5;ctx.strokeText(driver.code,x+10,y-4);
      ctx.fillStyle="#fff";ctx.fillText(driver.code,x+10,y-4);
    }
  }
}
