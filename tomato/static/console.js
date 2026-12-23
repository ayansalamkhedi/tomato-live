"use strict";
const $ = id => document.getElementById(id);
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
const questions = document.querySelectorAll("#questions button");
const steps = [...document.querySelectorAll("#steps li")];
const dots = [[108,235],[175,217],[234,201],[282,189],[278,171],[273,150],
              [320,137],[387,119],[451,102],[500,89],[550,84]];
const path = points => "M" + points.map(p => p.join(" ")).join(" L");
$("route").setAttribute("d",path(dots));
$("ahead").setAttribute("d",path(dots));
let customer, order, origin, controller, eventCount, lastState, demoId = 0;
const gps = ([x,y]) => ({lat: origin.lat+(235-y)*.000035, lng: origin.lng+(x-108)*.000038});
const auth = a => a ? {Authorization:"Bearer "+a.token} : {};

async function api(url, actor, body, extra={}) {
  const opts = {headers:{...auth(actor), ...extra}, signal:controller?.signal};
  if (body !== undefined) {
    opts.method = "POST";
    opts.headers["Content-Type"] = "application/json";
    opts.body = typeof body === "string" ? body : JSON.stringify(body);
  }
  const res = await fetch(url,opts);
  const data = await res.json();
  if (!res.ok) throw new Error(data.error?.message || "HTTP "+res.status);
  return data;
}
async function pay() {
  // The brief publishes this mock signing key. Never put a private provider key in a browser.
  const raw = JSON.stringify({id:crypto.randomUUID(),type:"payment.succeeded",
    data:{order_id:order.id,amount:order.total}});
  const ts = Math.floor(Date.now()/1000);
  const bytes = new TextEncoder();
  const key = await crypto.subtle.importKey("raw",bytes.encode("whsec_aiopen_r2_test"),
    {name:"HMAC",hash:"SHA-256"},false,["sign"]);
  const sig = await crypto.subtle.sign("HMAC",key,bytes.encode(ts+"."+raw));
  const hex = Array.from(new Uint8Array(sig),b=>b.toString(16).padStart(2,"0")).join("");
  await api("/api/payments/webhook",null,raw,{"X-Signature":"t="+ts+",v1="+hex});
}
function receive(state) {
  lastState = state;
  const done = state.status === "DELIVERED";
  const n = done ? 6 : state.status === "PICKED_UP" ? 5 : state.rider_id ? 4 :
    state.status === "READY" ? 3 : state.paid ? 2 : 1;
  $("phase").textContent = state.status.replaceAll("_"," ");
  $("phase").classList.add("on");
  $("code").textContent = "#"+state.id.slice(0,8);
  $("rid").textContent = state.rider_id ? "#"+state.rider_id.slice(0,8) : "—";
  $("eta").textContent = done ? "Arrived" : state.eta_minutes ? state.eta_minutes+" min" : "—";
  steps.forEach((el,i)=>{
    el.classList.toggle("done",i<n);
    el.firstChild.textContent=i<n?"✓":i+1;
  });
  if (state.rider_location) {
    const loc = state.rider_location;
    const x = 108 + (loc.lng-origin.lng)/.000038, y = 235 - (loc.lat-origin.lat)/.000035;
    const idx = dots.findIndex(p=>Math.hypot(x-p[0],y-p[1])<1);
    if (idx>=0) {
      $("rider").setAttribute("opacity","1");
      $("rider").setAttribute("transform","translate("+x+" "+y+")");
      $("progress").setAttribute("d",path(dots.slice(0,idx+1)));
    }
  }
  if (done) $("rider").setAttribute("opacity","0");
  const line = document.createElement("div");
  line.className="line";
  for(const col of [new Date(state.timestamp*1000).toTimeString().slice(0,8),
                     state.type, state.status, state.eta_seconds == null ? "—" : state.eta_seconds+" s"]) {
    const cell = document.createElement("span");
    cell.textContent = col;
    line.append(cell);
  }
  $("log").prepend(line);
  $("count").textContent = ++eventCount + (eventCount===1?" event":" events");
}
async function listen(url) {
  const response = await fetch(url+"/track",{headers:auth(customer),signal:controller.signal});
  if (!response.ok) throw new Error("Tracking unavailable");
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  $("stream").textContent="SSE LIVE";
  $("stream").classList.add("on");
  let pending="";
  for (;;) {
    const {value,done} = await reader.read();
    if (done) break;
    const blocks=(pending+value).split("\n\n");
    pending=blocks.pop();
    for (const block of blocks) {
      const data=block.split("\n").find(s=>s.startsWith("data: "));
      if (data) receive(JSON.parse(data.slice(6)));
    }
  }
  if (lastState?.status !== "DELIVERED") throw new Error("Stream ended early");
  $("stream").textContent="SSE COMPLETE";
  $("stream").classList.remove("on");
}
function reset() {
  demoId++;
  eventCount=0; lastState=null;
  $("run").disabled=true; $("runText").textContent="Running demo…";
  $("log").replaceChildren();
  $("notice").hidden=true; $("tools").hidden=true;
  $("answer").textContent="Select a question during or after the demo.";
  $("progress").removeAttribute("d"); $("rider").setAttribute("opacity","0");
  $("phase").textContent="STARTING"; $("phase").classList.remove("on");
  $("count").textContent="0 events";
  steps.forEach((el,i)=>{el.classList.remove("done");el.firstChild.textContent=i+1;});
  for (const id of ["code","rid","eta"]) $(id).textContent="—";
  questions.forEach(b=>b.disabled=true);
  controller?.abort();
  controller=new AbortController();
}
function notice(s) { $("notice").hidden=false; $("notice").textContent=s; }

async function drive(url,rider,restaurant) {
  const status=(actor,status)=>api(url+"/status",actor,{status});
  const prefix="/api/riders/"+rider.id;
  for(let i=0;!lastState;i++) {
    if (i>70) throw new Error("No tracking snapshot. Check proxy buffering.");
    await sleep(100);
  }
  await sleep(850); await pay(); await sleep(800);
  await status(restaurant,"ACCEPTED"); await sleep(800); await status(restaurant,"READY");
  let offer;
  for (let i=0;!offer && i<40;i++) {
    await sleep(250);
    const data=await api(prefix+"/offers",rider);
    offer=data.offers.find(f=>f.order_id===order.id);
  }
  if (!offer) throw new Error("No offer for the demo rider. Please retry with a fresh test order.");
  await sleep(500);
  await api(prefix+"/offers/"+offer.offer_id+"/accept",rider,{});
  await sleep(1000); await status(rider,"PICKED_UP");
  for (const dot of dots.slice(1)) {
    await sleep(780);
    await api(prefix+"/location",rider,gps(dot));
  }
  await sleep(800);
  await status(rider,"DELIVERED");
}
$("run").onclick=async()=>{
  reset();
  const timeout=setTimeout(()=>controller.abort(),50000);
  try {
    origin={lat:22.82+Math.random()*.03,lng:75.54+Math.random()*.03};
    const actors=await api("/api/eval/actors",null,{riders:1,restaurants:1,customers:1,near:origin,rider_capacity:2});
    const rider=actors.riders[0], restaurant=actors.restaurants[0];
    customer=actors.customers[0];
    await api("/api/riders/"+rider.id+"/location",rider,origin);
    order=await api("/api/orders",customer,{restaurant_id:restaurant.id,
      delivery_location:gps(dots.at(-1)),items:[{name:"Poha",quantity:2,price:45}]},
      {"Idempotency-Key":crypto.randomUUID()});
    questions.forEach(b=>b.disabled=false);
    const url="/api/orders/"+order.id;
    await Promise.all([listen(url),drive(url,rider,restaurant)]);
  } catch (e) {
    controller.abort();
    $("stream").textContent="SSE OFFLINE"; $("stream").classList.remove("on");
    questions.forEach(b=>b.disabled=true);
    notice(e.message+" Start a new demo to retry.");
  } finally {
    clearTimeout(timeout); $("run").disabled=false; $("runText").textContent="Run again";
  }
};
questions.forEach(button=>button.onclick=async()=>{
  const id=demoId;
  try {
    const r=await api("/api/support/ask",customer,{order_id:order.id,question:button.textContent});
    if (id!==demoId) return;
    $("answer").textContent=r.answer.replace(order.id,"#"+order.id.slice(0,8));
    $("trace").textContent=JSON.stringify(r.tool_calls,null,2);
    $("tools").hidden=false;
  } catch(e) { if (id===demoId) $("answer").textContent=e.message; }
});
api("/health").then(h=>{
  $("health").textContent="API online"; $("health").classList.add("ok");
  if (!h.demo_enabled) notice("Demo disabled. The API reference is available above.");
  else if (!window.isSecureContext) notice("Open via localhost or HTTPS to sign a test payment.");
  else $("run").disabled=false;
}).catch(()=>notice("Could not reach the API. Check /health."));
