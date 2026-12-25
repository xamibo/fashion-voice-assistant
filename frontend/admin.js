const statusBox = document.getElementById("admin-status");
const dashboard = document.getElementById("dashboard");
const loginForm = document.getElementById("login-form");
const setupForm = document.getElementById("setup-form");
const signedInBox = document.getElementById("signed-in");
// The session lives in an HttpOnly cookie the page can't read. The CSRF token is
// kept only in memory and sent with every change.
let csrfToken = "";
let currentStaff = null;

async function api(url, options={}) {
  const method = (options.method || "GET").toUpperCase();
  const headers = {...(options.headers||{})};
  if (method !== "GET") headers["X-CSRF-Token"] = csrfToken;
  const response = await fetch(url, {...options, headers, credentials: "same-origin"});
  const data = await response.json().catch(()=>({detail:"Invalid server response"}));
  if (response.status === 401 && !url.startsWith("/api/auth/")) { showSignedOut(false); }
  if (!response.ok) throw new Error(data.detail || "Request failed");
  return data;
}
function jsonBody(payload) { return {headers:{"Content-Type":"application/json"}, body: JSON.stringify(payload)}; }

function showSignedOut(setupNeeded) {
  csrfToken = ""; currentStaff = null;
  dashboard.hidden = true; signedInBox.hidden = true;
  loginForm.hidden = setupNeeded; setupForm.hidden = !setupNeeded;
  document.getElementById("access-title").textContent = setupNeeded ? "Set up the shop owner" : "Staff sign-in";
}
async function showSignedIn(result) {
  csrfToken = result.csrf_token; currentStaff = result.staff;
  loginForm.hidden = true; setupForm.hidden = true; signedInBox.hidden = false;
  document.getElementById("access-title").textContent = "Signed in";
  document.getElementById("signed-in-as").textContent = `${currentStaff.username} (${currentStaff.role})`;
  document.getElementById("staff-panel").hidden = currentStaff.role !== "owner";
  try { await loadDashboard(); dashboard.hidden = false; statusBox.textContent = ""; }
  catch (e) { statusBox.textContent = e.message; }
}
async function checkSession() {
  try {
    const s = await api("/api/auth/staff/status");
    if (s.signed_in) await showSignedIn(s); else showSignedOut(s.setup_needed);
  } catch (e) { statusBox.textContent = e.message; }
}
loginForm.addEventListener("submit", async event => {
  event.preventDefault();
  const payload = Object.fromEntries(new FormData(loginForm).entries());
  try { const r = await api("/api/auth/staff/login", {method:"POST", ...jsonBody(payload)}); loginForm.reset(); await showSignedIn(r); }
  catch (e) { statusBox.textContent = e.message; }
});
setupForm.addEventListener("submit", async event => {
  event.preventDefault();
  const payload = Object.fromEntries(new FormData(setupForm).entries());
  try { const r = await api("/api/auth/staff/setup", {method:"POST", ...jsonBody(payload)}); setupForm.reset(); await showSignedIn(r); statusBox.textContent = "Owner account created. You can remove ADMIN_TOKEN from .env now."; }
  catch (e) { statusBox.textContent = e.message; }
});
document.getElementById("logout").addEventListener("click", async () => {
  try { await api("/api/auth/staff/logout", {method:"POST"}); } catch (e) { /* already signed out */ }
  showSignedOut(false); statusBox.textContent = "Signed out.";
});

async function loadStaff() {
  if (!currentStaff || currentStaff.role !== "owner") return;
  const {staff} = await api("/api/admin/staff");
  const body = document.getElementById("staff-table"); body.replaceChildren();
  staff.forEach(s => {
    const tr = document.createElement("tr");
    tr.append(cell(s.username), cell(s.role), cell(s.active ? "Active" : "Disabled"),
              cell(s.last_login_at ? new Date(s.last_login_at).toLocaleString() : "Never"));
    const td = document.createElement("td");
    if (s.id !== currentStaff.id) {
      const toggle = document.createElement("button"); toggle.type = "button"; toggle.className = "secondary";
      toggle.textContent = s.active ? "Disable" : "Enable";
      toggle.addEventListener("click", async () => {
        try { await api(`/api/admin/staff/${s.id}`, {method:"PATCH", ...jsonBody({active: !s.active})}); await loadStaff(); }
        catch (e) { statusBox.textContent = e.message; }
      });
      td.append(toggle);
    }
    tr.append(td); body.append(tr);
  });
}
document.getElementById("staff-form").addEventListener("submit", async event => {
  event.preventDefault();
  const form = event.currentTarget;
  try { await api("/api/admin/staff", {method:"POST", ...jsonBody(Object.fromEntries(new FormData(form).entries()))});
        form.reset(); statusBox.textContent = "Account added."; await loadStaff(); }
  catch (e) { statusBox.textContent = e.message; }
});
function cell(text) { const td=document.createElement("td"); td.textContent=text ?? ""; return td; }

async function loadDashboard() {
  const [summary, productsData, ordersData, offersData, consentsData, indexStatus, notificationsData] = await Promise.all([
    api("/api/admin/summary"), api("/api/admin/products"), api("/api/admin/orders"),
    api("/api/admin/offers"), api("/api/admin/call-consents"), api("/api/admin/search-index"),
    api("/api/admin/notifications")
  ]);
  showIndexStatus(indexStatus);
  loadStaff().catch(e=>{statusBox.textContent=e.message;});
  showNotifications(notificationsData.notifications);
  if (window.loadInsights) loadInsights().catch(e=>{statusBox.textContent=e.message;});
  document.getElementById("metric-products").textContent=summary.product_count;
  document.getElementById("metric-orders").textContent=summary.order_count;
  document.getElementById("metric-revenue").textContent=`₹${summary.revenue}`;
  document.getElementById("metric-low").textContent=summary.low_stock_count;
  const productBody=document.getElementById("products-table"); productBody.replaceChildren();
  productsData.products.forEach(p=>{
    const tr=document.createElement("tr");
    tr.append(cell(p.name),cell(`₹${p.price}`),cell(p.stock));
    const imageCell=document.createElement("td");
    if(p.image_url){
      const preview=document.createElement("img");
      preview.src=p.image_url; preview.alt=p.name; preview.loading="lazy";
      preview.style.width="64px"; preview.style.height="76px";
      preview.style.objectFit="cover"; preview.style.borderRadius="8px";
      preview.style.display="block"; preview.style.marginBottom="5px";
      imageCell.append(preview);
    }
    const imagePath=document.createElement("small");
    imagePath.textContent=p.image_url||"No image";
    imageCell.append(imagePath); tr.append(imageCell);
    const td=document.createElement("td");
    const edit=document.createElement("button"); edit.textContent="Edit";
    edit.addEventListener("click",async()=>{
      const name=prompt("Product name:",p.name); if(name===null)return;
      const category=prompt("Category:",p.category); if(category===null)return;
      const color=prompt("Colour:",p.color||""); if(color===null)return;
      const size=prompt("Sizes (comma separated):",p.size||""); if(size===null)return;
      const price=prompt("Price (₹):",p.price); if(price===null)return;
      const stock=prompt("Stock:",p.stock); if(stock===null)return;
      const image_url=prompt("Image URL (https://...):",p.image_url||""); if(image_url===null)return;
      const description=prompt("Description:",p.description||""); if(description===null)return;
      try {
        await api(`/api/admin/products/${p.id}`,{method:"PUT",headers:{"Content-Type":"application/json"},
          body:JSON.stringify({...p,name,category,color,size,price:Number(price),stock:Number(stock),image_url,description})});
        statusBox.textContent="Product updated.";
        await loadDashboard();
      } catch(e){statusBox.textContent=e.message;}
    });
    const del=document.createElement("button"); del.textContent="Delete"; del.className="secondary";
    del.addEventListener("click",async()=>{
      if(!confirm(`Delete ${p.name}?`))return;
      try{await api(`/api/admin/products/${p.id}`,{method:"DELETE"});await loadDashboard();}
      catch(e){statusBox.textContent=e.message;}
    });
    td.append(edit,del);tr.append(td);productBody.append(tr);
  });

  const offersBody=document.getElementById("offers-table"); offersBody.replaceChildren();
  offersData.offers.forEach(o=>{
    const tr=document.createElement("tr");
    const discount=o.discount_type==="percentage"?`${o.discount_value}%`:`₹${o.discount_value}`;
    tr.append(cell(o.title),cell(discount),cell(`${o.starts_at||"Now"} – ${o.ends_at||"No end date"}`),cell(o.active?"Active":"Inactive"));
    const td=document.createElement("td");
    const edit=document.createElement("button"); edit.textContent="Edit";
    edit.addEventListener("click",async()=>{
      const title=prompt("Offer title:",o.title); if(title===null)return;
      const description=prompt("Description:",o.description||""); if(description===null)return;
      const discount_value=prompt("Discount value:",o.discount_value); if(discount_value===null)return;
      const coupon_code=prompt("Coupon code:",o.coupon_code||""); if(coupon_code===null)return;
      const terms=prompt("Terms:",o.terms||""); if(terms===null)return;
      const payload={...o,title,description,discount_value:Number(discount_value),coupon_code,terms};
      try{await api(`/api/admin/offers/${o.id}`,{method:"PUT",headers:{"Content-Type":"application/json"},body:JSON.stringify(payload)});statusBox.textContent="Offer updated.";await loadDashboard();}
      catch(e){statusBox.textContent=e.message;}
    });
    const del=document.createElement("button");del.textContent="Delete";del.className="secondary";
    del.addEventListener("click",async()=>{if(!confirm(`Delete offer ${o.title}?`))return;try{await api(`/api/admin/offers/${o.id}`,{method:"DELETE"});await loadDashboard();}catch(e){statusBox.textContent=e.message;}});
    td.append(edit,del);tr.append(td);offersBody.append(tr);
  });
  const consentBody=document.getElementById("consents-table"); consentBody.replaceChildren();
  consentsData.consents.forEach(c=>{const tr=document.createElement("tr");tr.append(cell(c.phone),cell(c.consent_status),cell(c.consent_scope),cell(c.consent_recorded_at||c.opted_out_at));consentBody.append(tr);});

  const orderBody=document.getElementById("orders-table");orderBody.replaceChildren();
  ordersData.orders.forEach(o=>{
    const tr=document.createElement("tr");
    const paymentLabels={paid:"Paid",cod:"Cash on delivery",pending:"Waiting for payment",failed:"Failed",
      refund_due:"REFUND DUE",cancelled:"Cancelled"};
    const method=o.payment_method==="online"?"Online":o.payment_method==="cod"?"COD":"Demo order";
    const payment=[method,paymentLabels[o.payment_status]||"",o.gateway_payment_id||""].filter(Boolean).join("\n");
    tr.append(cell(o.order_number),cell(`${o.customer_name}\n${o.phone}`),cell(o.items),cell(`₹${o.total}`),cell(payment),cell(o.status));
    const td=document.createElement("td");
    const select=document.createElement("select");
    const adminStatuses=["Received","Confirmed","Packed","Shipped","Delivered","Cancelled"];
    if(!adminStatuses.includes(o.status)){
      // "Pending payment" / "Payment failed" are set by the payment flow, not by staff.
      const current=document.createElement("option");current.textContent=o.status;current.value="";
      current.selected=true;current.disabled=true;select.append(current);
    }
    adminStatuses.forEach(s=>{
      const option=document.createElement("option");option.value=s;option.textContent=s;option.selected=s===o.status;select.append(option);
    });
    const save=document.createElement("button");save.textContent="Save";
    save.addEventListener("click",async()=>{
      if(!select.value){statusBox.textContent="Choose a new status first.";return;}
      try{
        const result=await api(`/api/admin/orders/${o.order_number}`,{method:"PATCH",headers:{"Content-Type":"application/json"},body:JSON.stringify({status:select.value})});
        await loadDashboard();
        statusBox.textContent=result.payment_status==="refund_due"
          ?`Order ${o.order_number} cancelled. It was paid online: refund it from the Razorpay dashboard.`
          :`Order ${o.order_number} updated.`;
      }
      catch(e){statusBox.textContent=e.message;}
    });
    td.append(select,save);tr.append(td);orderBody.append(tr);
  });
}
document.getElementById("product-form").addEventListener("submit",async event=>{
  event.preventDefault();
  const payload=Object.fromEntries(new FormData(event.currentTarget).entries());
  payload.price=Number(payload.price);payload.stock=Number(payload.stock);
  try{
    await api("/api/admin/products",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(payload)});
    event.currentTarget.reset();statusBox.textContent="Product added.";await loadDashboard();
  }catch(e){statusBox.textContent=e.message;}
});

checkSession();


document.getElementById("offer-form").addEventListener("submit",async event=>{
  event.preventDefault();
  const form=event.currentTarget; const payload=Object.fromEntries(new FormData(form).entries());
  payload.discount_value=Number(payload.discount_value);payload.active=form.elements.active.checked;
  try{await api("/api/admin/offers",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(payload)});form.reset();form.elements.active.checked=true;statusBox.textContent="Offer added and available to RAG when active.";await loadDashboard();}
  catch(e){statusBox.textContent=e.message;}
});

document.getElementById("consent-form").addEventListener("submit",async event=>{
  event.preventDefault(); const payload=Object.fromEntries(new FormData(event.currentTarget).entries());
  payload.consent=payload.consent==="true";
  try{await api("/api/admin/call-consents",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(payload)});statusBox.textContent="Consent status saved.";await loadDashboard();}
  catch(e){statusBox.textContent=e.message;}
});

function showNotifications(rows){
  const body=document.getElementById("notifications-table"); body.replaceChildren();
  if(!rows.length){const tr=document.createElement("tr");const td=cell("No messages yet.");td.colSpan=5;tr.append(td);body.append(tr);return;}
  rows.forEach(n=>{
    const tr=document.createElement("tr");
    const status=n.error?`${n.status}: ${n.error}`:n.status;
    tr.append(cell(n.order_number),cell(n.event.replaceAll("_"," ")),cell(n.channel||"—"),cell(status),
      cell(new Date(n.updated_at).toLocaleString()));
    body.append(tr);
  });
}

function showIndexStatus(s){
  const states={ready:"Ready",building:"Building (keyword search is used meanwhile)",
    unavailable:"Unavailable, using keyword search",not_started:"Not started"};
  const parts=[`State: ${states[s.state]||s.state}`];
  if(s.state==="ready")parts.push(`${s.documents} documents`,`model ${s.embedding_model}`);
  if(s.error)parts.push(`Error: ${s.error}`);
  document.getElementById("index-status").textContent=parts.join(" · ");
}
document.getElementById("index-rebuild").addEventListener("click",async()=>{
  statusBox.textContent="Rebuilding search index...";
  try{
    const result=await api("/api/admin/search-index/rebuild",{method:"POST"});
    showIndexStatus(result.status);
    statusBox.textContent=`Search index synced: ${result.synced.embedded} embedded, ${result.synced.deleted} removed.`;
  }catch(e){statusBox.textContent=e.message;}
});

document.getElementById("campaign-preview").addEventListener("click",async()=>{
  const activeOffer=await api("/api/admin/offers").then(d=>d.offers.find(o=>o.active));
  const output=document.getElementById("campaign-script");
  if(!activeOffer){output.textContent="Add an active offer first.";return;}
  const payload={title:activeOffer.title,description:activeOffer.description||"",discount_type:activeOffer.discount_type,discount_value:activeOffer.discount_value,active:true};
  try{const result=await api("/api/admin/campaign-preview",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(payload)});output.textContent=result.message+"\n\n"+result.script;}
  catch(e){output.textContent=e.message;}
});
