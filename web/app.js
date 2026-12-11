/* UpdateHub v0.6 - frontend */
let APPS = [], CFG = {}, TASKS = [], GROUPS = [];
let PAGE = 'apps', QUERY = '', QUERY2 = '', GROUP = '全部', GROUP2 = '全部';
let VIEW = localStorage.getItem('uh_view') || 'card';
let VIEW2 = localStorage.getItem('uh_view2') || 'card';
let RESOLVED = null;
let APP_VER = '';
let PREVIEW = null;

const $ = id => document.getElementById(id);
function toast(m){ const t=$('toast')||(()=>{const e=document.createElement('div');e.id='toast';e.className='toast';document.body.appendChild(e);return e})(); t.textContent=m;t.classList.add('show');clearTimeout(t._t);t._t=setTimeout(()=>t.classList.remove('show'),2600); }
const esc = s => String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
async function api(u,o={}){ const r=await fetch(u,o); return r.json(); }
const post=(u,b)=>api(u,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(b||{})});
const put=(u,b)=>api(u,{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify(b||{})});
const del=u=>api(u,{method:'DELETE'});

let RL_PREVIEW = false;
const RL_PREVIEW_TEXT = 'GitHub API 额度已用尽（预计 15:53 恢复）　·　匿名每小时仅 60 次请求，建议绑定 GitHub Token 提升到 5000 次/小时';
function showRl(html){
  const box=$('rl-banner'); if(!box) return;
  $('rl-text').innerHTML = html;
  box.style.display='flex';
}
async function refreshRateLimit(){
  const box=$('rl-banner'); if(!box) return;
  if(RL_PREVIEW){ showRl(RL_PREVIEW_TEXT); return; }
  try{
    const r = await api('/api/rate-limit');
    if(RL_PREVIEW){ showRl(RL_PREVIEW_TEXT); return; }   // 等待期间被切到预览
    if(r.limited && !r.token_set){
      showRl(`GitHub API 额度已用尽${r.reset_at?'（预计 '+esc(r.reset_at)+' 恢复）':''}　·　匿名每小时仅 60 次请求，建议绑定 GitHub Token 提升到 5000 次/小时`);
    } else box.style.display='none';
  }catch(e){}
}
async function loadAll(){
  const [a,c,t,h] = await Promise.all([api('/api/apps'),api('/api/config'),api('/api/tasks'),api('/api/health')]);
  APPS=a.apps||[]; CFG=c; TASKS=t.tasks||[]; APP_VER=(h&&h.version)||'';
  try{ const g=await api('/api/groups'); GROUPS=g.groups||[]; }catch(e){ GROUPS=[]; }
  renderAll();
  refreshRateLimit();
}
async function loadCfg(){
  CFG = await api('/api/config');
  document.documentElement.dataset.theme = CFG.theme||'light';
  $('btn-theme').textContent = CFG.theme==='dark'?'☀️':'🌙';
  $('daily-dot').className = 'dot' + (CFG.daily_enabled?'':' off');
  $('daily-text').textContent = CFG.daily_enabled ? ('每日 '+CFG.daily_time) : '自动检查已关闭';
}

function statusBadge(s){
  const m={outdated:['有更新','outdated'],up_to_date:['已最新','up_to_date'],error:['异常','error'],ignored:['已忽略','ignored'],no_repo:['未绑定','no_repo'],unknown:['未检查','unknown']};
  const [l,c]=m[s]||m.unknown; return `<span class="badge ${c}">${l}</span>`;
}
function groupOptions(sel){ return GROUPS.map(g=>`<option value="${esc(g)}" ${g===sel?'selected':''}>${esc(g)}</option>`).join(''); }

function renderAll(){
  const outd = APPS.filter(a=>a.status==='outdated').length;
  $('tab-upd-count').textContent = outd;
  $('tab-upd-count').style.display = outd?'inline-block':'none';
  renderTasks();
  renderApps();
  renderUpdates();
}

const fmtB = n => {
  n = Number(n)||0;
  if (n < 1024) return n + ' B';
  const u = ['KB','MB','GB']; let i = -1;
  do { n /= 1024; i++; } while (n >= 1024 && i < 2);
  return n.toFixed(1) + ' ' + u[i];
};

function taskActions(t){
  const st=t.status||'', eng=t.engine||'builtin';
  const busy = ['downloading','paused','installing'].includes(st);
  const out=[];
  if(st==='downloading' && eng!=='idm')
    out.push(`<button class="ico" data-tact="pause" data-id="${t.id}" title="暂停下载">⏸</button>`);
  if(st==='paused')
    out.push(`<button class="ico" data-tact="resume" data-id="${t.id}" title="继续下载">▶</button>`);
  if(!busy){
    const hasPkg = !t.package_deleted;
    out.push(`<button class="ico" data-tact="install" data-id="${t.id}" title="${hasPkg?'用这个安装包重新安装':'安装包已删除，重新下载'}">${hasPkg?'🔁':'⬇'}</button>`);
  }
  out.push(`<button class="ico del" data-tact="del" data-id="${t.id}" title="删除这条记录">✕</button>`);
  return out.join('');
}

function renderTasks(){
  // 角标只统计"正在下载"的数量
  const dl = TASKS.filter(t=>t.status==='downloading').length;
  const cnt=$('tab-dl-count');
  if(cnt){ cnt.textContent = dl; cnt.style.display = dl?'inline-block':'none'; }
  const tc=$('tasks-count'); if(tc) tc.textContent = TASKS.length ? `共 ${TASKS.length} 个` : '';
  const empty=$('empty-tasks'); if(empty) empty.style.display = TASKS.length?'none':'block';
  const host=$('tasks'); if(!host) return;
  host.innerHTML = TASKS.slice(0,20).map(t=>{
    const st=t.status||'';
    const label={downloading:'下载中',done:'已下载',installing:'安装中',installed:'已安装',install_failed:'安装失败',timeout:'超时',error:'失败'}[st]||st;
    const engine = t.engine==='idm' ? 'IDM' : '内置';
    const pct = (typeof t.percent==='number') ? t.percent : null;
    const busy = st==='downloading'||st==='installing';
    const bar = busy ? `<div class="prog"><div class="prog-bar" style="width:${pct!=null?Math.max(2,Math.min(100,pct)):100}%${pct==null?';opacity:.45':''}"></div></div>` : '';
    const bits = [t.stage, t.message, t.speed?fmtB(t.speed)+'/s':'', pct!=null?pct+'%':''].filter(Boolean);
    return `<div class="task ${st}">
      <div class="t-main">
        <div class="t-line">
          <span class="t-file">📥 ${esc(t.filename)}</span>
          <span class="t-eng">${engine}</span>
          <span class="st ${st}">${label}</span>
        </div>
        ${bar}
        <div class="t-sub">${esc(bits.join(' · ') || ('→ '+(t.dest||'')))}</div>
        ${t.package_deleted?'<div class="t-note">安装包已按设置删除</div>':''}
        ${t.error?`<div class="t-err">${esc(t.error)}</div>`:''}
      </div>
      <div class="t-acts">${taskActions(t)}</div>
    </div>`;
  }).join('');
  host.querySelectorAll('[data-tact]').forEach(el=>{
    el.onclick=async e=>{
      e.stopPropagation();
      const act=el.dataset.tact, id=el.dataset.id;
      const url={pause:'/api/task-pause',resume:'/api/task-resume',install:'/api/task-install',del:'/api/task-cancel'}[act];
      if(act==='del' && !confirm('删除这条下载记录？\n（不会删除已经下载的文件）')) return;
      try{
        const r=await post(url,{id});
        if(!r.ok) toast(r.message||'操作失败');
        else { toast(r.message||'已处理'); if(act==='install'||act==='del') setTimeout(pollTasks,600); }
        await refreshTasks();
      }catch(err){ toast('失败：'+err.message); }
    };
  });
}

async function refreshTasks(){
  const d=await api('/api/tasks'); TASKS=d.tasks||[]; renderTasks();
}

function filteredApps(){
  const groups=['全部',...new Set(APPS.map(a=>a.group||'未分组'))];
  return groups;
}
function avatarHtml(a){
  const ini=(a.name||'?').charAt(0).toUpperCase();
  const v = encodeURIComponent((a.icon_source||'') + '|' + (a.exe_path||''));
  return a.has_icon
    ? `<div class="avatar has-img"><img src="/api/icon/${a.id}?v=${v}" alt="" loading="lazy" onerror="this.parentNode.classList.remove('has-img');this.parentNode.textContent='${esc(ini)}'"></div>`
    : `<div class="avatar">${esc(ini)}</div>`;
}
const ST_LABEL={outdated:'有更新',up_to_date:'已最新',error:'异常',ignored:'已忽略',no_repo:'未绑定',unknown:'未检查'};
const ST_COLOR={outdated:'var(--warn)',up_to_date:'var(--ok)',error:'var(--err)',ignored:'var(--ignore)',no_repo:'var(--muted)',unknown:'var(--muted)'};

/* 紧凑卡片：左整高图标 + 右四行（名称 / 版本 / 功能按钮 / 分组）；双击启动 */
function cardHtml(a){
  const isUpd=a.status==='outdated';
  const st=a.status||'unknown';
  const canRun=!!a.local_path;
  const tip = canRun ? `双击启动 ${a.name}\n路径：${a.local_path}` : `${a.name}\n未设置本地路径，双击无法启动`;
  const iconTip = `${a.name}\n图标可在详情页自定义修改`;
  return `<div class="card mini ${st}" data-id="${a.id}" data-run="${canRun?1:0}" title="${esc(tip)}">
    <div class="avatar-wrap" title="${esc(iconTip)}">${avatarHtml(a)}</div>
    <div class="mi-body">
      <div class="mi-name-row">
        <span class="mi-name" title="${esc(a.name)}">${esc(a.name)}</span>
        <span class="mi-dot" style="background:${ST_COLOR[st]||'var(--muted)'}" title="${ST_LABEL[st]||st}"></span>
      </div>
      <div class="mi-ver" title="本地 ${esc(a.local_version||'—')} → 最新 ${esc(a.latest_version||'—')}">
        <span class="lo">${esc(a.local_version||'—')}</span><span class="ar">→</span><span class="hi ${isUpd?'new':''}">${esc(a.latest_version||'—')}</span>
      </div>
      <div class="mi-acts">
        ${canRun?`<button class="ico" data-act="folder" data-id="${a.id}" title="打开所在目录">📁</button>`:''}
        ${isUpd?`<button class="ico warn" data-act="inst" data-id="${a.id}" title="一键下载安装">⬇</button>`
               :(a.owner_repo?`<button class="ico" data-act="check" data-id="${a.id}" title="检查更新">🔄</button>`:'')}
        <button class="ico" data-act="detail" data-id="${a.id}" title="详情 / 分组 / 图标 / 删除">⋯</button>
      </div>
      <div class="mi-group-row"><span class="mi-group">${esc(a.group||'未分组')}</span></div>
    </div>
  </div>`;
}

/* 列表视图：一行一个 */
function rowHtml(a){
  const isUpd=a.status==='outdated';
  const st=a.status||'unknown';
  const canRun=!!a.local_path;
  const tip = canRun ? `双击启动 ${a.name}` : `${a.name}（未设置本地路径）`;
  return `<div class="row ${st}" data-id="${a.id}" data-run="${canRun?1:0}" title="${esc(tip)}">
    ${avatarHtml(a)}
    <div class="r-name" title="${esc(a.owner_repo||'')}">${esc(a.name)}<small>${esc(a.owner_repo||'未绑定仓库')}</small></div>
    <div class="r-grp">${esc(a.group||'未分组')}</div>
    <div class="r-ver"><span>${esc(a.local_version||'—')}</span><i>→</i><b class="${isUpd?'new':''}">${esc(a.latest_version||'—')}</b></div>
    <div class="r-st">${statusBadge(a.status)}</div>
    <div class="r-acts">
      ${canRun?`<button class="ico" data-act="folder" data-id="${a.id}" title="打开目录">📁</button>`:''}
      ${isUpd?`<button class="ico warn" data-act="inst" data-id="${a.id}" title="一键下载安装">⬇</button>`
             :(a.owner_repo?`<button class="ico" data-act="check" data-id="${a.id}" title="检查更新">🔄</button>`:'')}
      <button class="ico" data-act="detail" data-id="${a.id}" title="详情">⋯</button>
    </div>
  </div>`;
}

function renderApps(){
  const groups=filteredApps();
  $('groups').innerHTML=groups.map(g=>`<div class="chip ${g===GROUP?'active':''}" data-g="${esc(g)}">${esc(g)}</div>`).join('');
  document.querySelectorAll('#groups .chip').forEach(el=>el.onclick=()=>{GROUP=el.dataset.g;renderApps();});
  const q=$('q').value.toLowerCase();
  const list=APPS.filter(a=>(GROUP==='全部'||(a.group||'未分组')===GROUP) &&
    `${a.name} ${a.owner_repo} ${a.local_path} ${(a.tags||[]).join(' ')}`.toLowerCase().includes(q));
  const grid=$('grid-apps');
  grid.className='grid '+(VIEW==='list'?'list':'mini');
  grid.innerHTML=list.map(VIEW==='list'?rowHtml:cardHtml).join('');
  grid.dataset.view=VIEW;
  $('empty-apps').style.display=list.length?'none':'block';
  bindCards('grid-apps');
}

function renderUpdates(){
  const ups=APPS.filter(a=>a.status==='outdated');
  const groups=['全部',...new Set(ups.map(a=>a.group||'未分组'))];
  $('groups2').innerHTML=groups.map(g=>`<div class="chip ${g===GROUP2?'active':''}" data-g="${esc(g)}">${esc(g)}</div>`).join('');
  document.querySelectorAll('#groups2 .chip').forEach(el=>el.onclick=()=>{GROUP2=el.dataset.g;renderUpdates();});
  const q=$('q2').value.toLowerCase();
  const list=ups.filter(a=>(GROUP2==='全部'||(a.group||'未分组')===GROUP2) &&
    `${a.name} ${a.owner_repo}`.toLowerCase().includes(q));
  const grid=$('grid-updates');
  grid.className='grid '+(VIEW2==='list'?'list':'mini');
  grid.innerHTML=list.map(VIEW2==='list'?rowHtml:cardHtml).join('');
  $('empty-updates').style.display=list.length?'none':'block';
  bindCards('grid-updates');
}

function bindCards(gridId){
  document.querySelectorAll('#'+gridId+' [data-act]').forEach(el=>{
    const act=el.dataset.act, id=el.dataset.id;
    if(act==='detail') el.onclick=e=>{e.stopPropagation();openDetail(id);};
    else if(act==='folder') el.onclick=e=>{e.stopPropagation();openFolder(id,el);};
    else if(act==='check') el.onclick=e=>{e.stopPropagation();checkOne(id);};
    else if(act==='inst') el.onclick=e=>{e.stopPropagation();installOne(id);};
  });
  // 双击卡片启动软件
  document.querySelectorAll('#'+gridId+' .card, #'+gridId+' .row').forEach(el=>{
    if(el.dataset.dblBound) return;
    el.dataset.dblBound='1';
    el.addEventListener('dblclick', e=>{
      if(e.target.closest('button')) return;
      const id=el.dataset.id;
      if(el.dataset.run!=='1'){ toast('这个软件没设置本地路径，先在详情里补上'); return; }
      launchApp(id);
    });
  });
}

function setView(which, v){
  if(which===1){ VIEW=v; localStorage.setItem('uh_view',v); }
  else { VIEW2=v; localStorage.setItem('uh_view2',v); }
  document.querySelectorAll('#view-switch .vs').forEach(b=>b.classList.toggle('active',b.dataset.view===VIEW));
  document.querySelectorAll('#view-switch2 .vs').forEach(b=>b.classList.toggle('active',b.dataset.view===VIEW2));
  renderApps(); renderUpdates();
}

async function checkOne(id){toast('检查中...');const d=await post('/api/check',{ids:[id]});APPS=d.apps||APPS;renderAll();const a=APPS.find(x=>x.id===id);refreshRateLimit();toast(a?`完成：${a.status==='outdated'?'发现 '+a.latest_version:a.status}`:'完成');}
async function checkAll(){
  // 刷新本地版本已并入这里：检查前先读磁盘上的 exe 版本，手动升级过的软件不会继续报有更新
  const b=$('btn-check');b.disabled=true;b.innerHTML='<span class="spin">🔄</span> 检查中...';
  try{
    const d=await post('/api/check',{});
    APPS=d.apps||APPS;renderAll();refreshRateLimit();
    if(d.rate_limited){toast(d.message||'API 限流');}
    else{
      const rv = d.refreshed?`，本地版本刷新 ${d.refreshed} 个`:'';
      toast(`检查 ${d.checked} 个，${APPS.filter(a=>a.status==='outdated').length} 个有更新${rv}`);
    }
  }
  catch(e){toast('失败：'+e.message);}finally{b.disabled=false;b.textContent='🔄 一键检查更新';}
}
async function installOne(id){
  toast('正在提交下载...');
  const d=await post('/api/download-release',{app_id:id,auto_install:CFG.auto_install||false});
  if(d.ok){
    TASKS.unshift(d.task); renderTasks();
    const tgt = d.install_dir ? `　安装位置：${d.install_dir}` : '';
    toast('已加入下载队列：'+(d.asset?.name||'')+(d.task?.engine==='idm'?'（IDM）':'（内置）')+tgt);
    setTimeout(pollTasks,800);
  }
  else toast('下载失败：'+(d.error||'未知'));
}
async function launchApp(id,btn){
  const a=APPS.find(x=>x.id===id);
  if(btn){btn.disabled=true;btn.classList.add('busy');}
  try{
    const r=await post('/api/launch',{app_id:id});
    if(r.ok) toast('已启动：'+(a?a.name:'')+'　'+r.message);
    else toast('启动失败：'+(r.message||'找不到可执行文件'));
  }catch(e){ toast('启动失败：'+e.message); }
  setTimeout(()=>{ if(btn){btn.disabled=false;btn.classList.remove('busy');} },1200);
}
async function openFolder(id,btn){
  try{
    const r=await post('/api/open-folder',{app_id:id});
    if(!r.ok) toast('打不开目录：'+(r.message||'路径不存在'));
  }catch(e){ toast('打不开目录：'+e.message); }
}
let TASK_SEEN = {};
async function pollTasks(){
  try{
    const d=await api('/api/tasks');
    TASKS=d.tasks||[]; renderTasks();
    let justDone=false;
    TASKS.forEach(t=>{
      const fin=['installed','install_failed','error','timeout','done'].includes(t.status);
      if(fin && !TASK_SEEN[t.id]){ TASK_SEEN[t.id]=1; if(t.status==='installed') justDone=true; }
    });
    if(justDone) await loadAll();                    // 装完刷新卡片上的版本/状态
    if(TASKS.some(t=>['downloading','installing'].includes(t.status))) setTimeout(pollTasks,1000);
  }catch(e){}
}
async function toggleIgnore(id){const a=APPS.find(x=>x.id===id);const v=a.ignore_version?'':(a.latest_version||a.local_version);await put('/api/apps/'+id,{app:{ignore_version:v}});await loadAll();toast(v?'已忽略 '+v:'已取消');}
async function removeApp(id){if(!confirm('确定移除记录？（不删除本地文件）'))return;await del('/api/apps/'+id);await loadAll();toast('已移除');}

/* ===== Release 资产：默认只显示与本机匹配的，展开才看全部 ===== */
let AST = { all:[], matchedCount:0, expanded:false };

function assetRowHtml(x){
  const other = x.match === false;
  return `<div class="asset${other?' other':''}">
    <span class="an" title="${esc(x.name)}">${esc(x.name)}${other?'<em class="plat">其他平台</em>':''}</span>
    <span class="as">${x.size?(x.size/1048576).toFixed(1)+' MB':''}</span>
    <a href="${esc(x.url)}" target="_blank" rel="noreferrer">下载 ↗</a>
  </div>`;
}

function renderAssets(){
  const host=$('d-assets-list'); if(!host) return;
  const all=AST.all;
  const matched=all.filter(x=>x.match!==false);
  const base = AST.matchedCount ? matched : all;
  const rows = AST.expanded ? all : base;
  host.className = 'assets-list' + (!AST.expanded && rows.length>3 ? ' collapsed' : '');
  host.innerHTML = rows.length ? rows.map(assetRowHtml).join('')
                               : '<div class="muted-sm">暂无资产（先点检查更新）</div>';
  const cnt=$('d-assets-count');
  if(cnt) cnt.textContent = matched.length && matched.length < all.length
    ? `匹配本机 ${matched.length} 个 / 共 ${all.length} 个`
    : `共 ${all.length} 个`;
  const tg=$('d-assets-toggle');
  if(tg){
    const need = all.length > 3 || (matched.length && matched.length < all.length);
    tg.style.display = need ? '' : 'none';
    tg.textContent = AST.expanded ? '收起' : '展开全部';
  }
}

function openDetail(id){
  const a=APPS.find(x=>x.id===id);if(!a)return;
  $('d-title').textContent=a.name;
  const list=a.assets||[];
  AST = { all:list, matchedCount:list.filter(x=>x.match!==false).length, expanded:false };
  $('d-body').innerHTML=`
    <div class="d-top">
      <div class="d-avatar" title="图标可在详情页自定义修改" onclick="$('d-icon-file').click()">${avatarHtml(a)}<span class="d-avatar-edit">换</span></div>
      <div class="d-top-info">
        <div class="field"><label>仓库</label><div>${a.owner_repo?`<a href="https://github.com/${esc(a.owner_repo)}" target="_blank" rel="noreferrer">${esc(a.owner_repo)} ↗</a>`:'未绑定'}</div></div>
        <div class="field"><label>版本</label><div>本地 ${esc(a.local_version||'—')} → 最新 ${esc(a.latest_version||'—')} ${a.version_source?`<span class="tag src">${esc(a.version_source)}</span>`:''}</div></div>
        <div class="field"><label>状态</label><div>${statusBadge(a.status)} ${esc(a.error||'')}</div></div>
      </div>
    </div>
    <div class="field"><label>本地路径</label><div class="mono">${esc(a.local_path||'—')}</div></div>
    <div class="field"><label>自定义分组</label><select onchange="quickGroup('${a.id}',this.value)">${groupOptions(a.group||'未分组')}</select></div>
    ${a.note?`<div class="field"><label>备注</label><div style="color:var(--warn)">${esc(a.note)}</div></div>`:''}
    <div class="d-actions">
      ${a.local_path?`<button class="btn sm go" onclick="launchApp('${a.id}')">▶ 启动</button>
      <button class="btn sm" onclick="openFolder('${a.id}')">📁 打开目录</button>`:''}
      <button class="btn sm" onclick="$('d-icon-file').click()">🖼 更换图标</button>
      ${a.owner_repo?`<button class="btn sm" onclick="fetchIcon('${a.id}',this)">🔗 从仓库取图标</button>`:''}
      ${a.owner_repo?`<button class="btn sm" onclick="checkOne('${a.id}')">🔄 检查更新</button>
      <button class="btn sm" onclick="toggleIgnore('${a.id}')">${a.ignore_version?'取消忽略':'忽略此版'}</button>`:''}
      <button class="btn sm danger" onclick="removeApp('${a.id}');closeM('m-detail')">移除记录</button>
      ${a.local_path?`<button class="btn sm danger-solid" onclick="deleteLocal('${a.id}')">🗑 删除本地文件</button>`:''}
    </div>
    <div class="assets-block">
      <div class="assets-head">
        <span>Release 资产 · <span id="d-assets-count"></span></span>
        <button class="btn xs" id="d-assets-toggle">展开全部</button>
      </div>
      <div class="assets-list" id="d-assets-list"></div>
    </div>
    <input type="file" id="d-icon-file" accept="image/*" style="display:none">
  `;
  const f=$('d-icon-file'); if(f) f.onchange=()=>uploadIcon(a.id,f);
  const tg=$('d-assets-toggle'); if(tg) tg.onclick=()=>{ AST.expanded=!AST.expanded; renderAssets(); };
  renderAssets();
  openM('m-detail');
}

async function fetchIcon(id,btn){
  if(btn){btn.disabled=true;btn.textContent='获取中...';}
  try{
    const r=await post('/api/icon-fetch',{app_id:id});
    await loadAll();
    toast(r.message||(r.ok?'图标已更新':'没有取到图标'));
    if(r.ok) openDetail(id);
  }catch(e){ toast('失败：'+e.message); }
  finally{ if(btn){btn.disabled=false;btn.textContent='🔗 从仓库取图标';} }
}
async function uploadIcon(id,input){
  const file=input.files&&input.files[0]; if(!file) return;
  const img=new Image();
  img.onload=async()=>{
    const c=document.createElement('canvas'); c.width=c.height=64;
    const g=c.getContext('2d');
    const k=Math.min(64/img.width,64/img.height);
    const w=img.width*k, h=img.height*k;
    g.clearRect(0,0,64,64);
    g.drawImage(img,(64-w)/2,(64-h)/2,w,h);
    const data=c.toDataURL('image/png');
    const r=await post('/api/app-icon',{app_id:id,data});
    if(r.ok){ await loadAll(); closeM('m-detail'); toast('图标已更新'); }
    else toast('失败：'+(r.message||'未知'));
  };
  img.onerror=()=>toast('图片读取失败，换一张试试');
  img.src=URL.createObjectURL(file);
}
async function deleteLocal(id){
  const a=APPS.find(x=>x.id===id); if(!a) return;
  if(!a.local_path){ toast('这个软件没有记录本地路径'); return; }
  if(!confirm('把下面这个目录移入回收站？\n\n'+a.name+'\n'+a.local_path+'\n\n移入回收站后可从回收站还原。')) return;
  if(!confirm('再次确认（不可撤销的是"从清单移除"）：\n\n'+a.local_path+'\n\n目录内所有文件都会进回收站，软件会从清单删除。')) return;
  toast('正在删除...');
  const r=await post('/api/delete-local',{app_id:id,confirm:true});
  if(r.ok){ closeM('m-detail'); await loadAll(); toast(r.message); }
  else toast('删除失败：'+(r.message||'未知'));
}
async function quickGroup(id,v){await put('/api/apps/'+id,{app:{group:v}});await loadAll();toast('分组已更新');closeM('m-detail');}

function openM(id){document.getElementById(id).classList.add('show');}
function closeM(id){document.getElementById(id).classList.remove('show');}

document.addEventListener('DOMContentLoaded',async()=>{
  $('toast')||(()=>{const e=document.createElement('div');e.id='toast';e.className='toast';document.body.appendChild(e);})();
  const qs = new URLSearchParams(location.search);
  const _v = qs.get('view');
  if (_v === 'list' || _v === 'card') { VIEW = _v; VIEW2 = _v; }
  const _p = qs.get('page');
  if (_p && ['apps','updates','downloads'].includes(_p)) { PAGE = _p; }
  await loadCfg(); await loadAll();

  // 顶部提示条：手动关闭后记住；UpdateHub 版本变化或软件数量变化（新装/新增）时重新显示
  const HINT_KEY='uh_hint_stamp';
  const hintStamp = APP_VER + '|' + APPS.length;
  let savedStamp=''; try{ savedStamp=localStorage.getItem(HINT_KEY)||''; }catch(e){}
  if(savedStamp === hintStamp){ $('hint').style.display='none'; }
  const hx=$('hint-x');
  if(hx) hx.onclick=()=>{ $('hint').style.display='none'; try{ localStorage.setItem(HINT_KEY,hintStamp); }catch(e){} };

  document.querySelectorAll('.tab').forEach(t=>t.onclick=()=>{
    document.querySelectorAll('.tab').forEach(x=>x.classList.remove('active'));
    t.classList.add('active');
    const p=t.dataset.page; PAGE=p;
    $('page-apps').style.display=p==='apps'?'block':'none';
    $('page-updates').style.display=p==='updates'?'block':'none';
    $('page-downloads').style.display=p==='downloads'?'block':'none';
  });
  document.querySelectorAll('.tab').forEach(t=>{
    t.classList.toggle('active', t.dataset.page===PAGE);
  });
  const _m = qs.get('modal');
  if (_m === 'm-settings') openSettings();
  else if (_m && document.getElementById(_m)) openM(_m);
  const _d = qs.get('detail'); if (_d) openDetail(_d === '1' ? (APPS[0]||{}).id : _d);
  if (qs.get('assets') === 'all') { AST.expanded = true; renderAssets(); }   // ?assets=all 预览"展开全部"
  if (qs.get('rl') === '1') { RL_PREVIEW = true; refreshRateLimit(); }   // ?rl=1 预览底部额度提醒样式
  $('page-apps').style.display=PAGE==='apps'?'block':'none';
  $('page-updates').style.display=PAGE==='updates'?'block':'none';
  $('page-downloads').style.display=PAGE==='downloads'?'block':'none';

  // 视图切换
  document.querySelectorAll('#view-switch .vs').forEach(b=>b.onclick=()=>setView(1,b.dataset.view));
  document.querySelectorAll('#view-switch2 .vs').forEach(b=>b.onclick=()=>setView(2,b.dataset.view));
  document.querySelectorAll('#view-switch .vs').forEach(b=>b.classList.toggle('active',b.dataset.view===VIEW));
  document.querySelectorAll('#view-switch2 .vs').forEach(b=>b.classList.toggle('active',b.dataset.view===VIEW2));
  const dd=$('dl-dest'); if(dd) dd.textContent = CFG.download_dir || '—';
  const dt=$('dl-target'); if(dt) dt.textContent = CFG.install_dir || '—';
  $('btn-check').onclick=checkAll;
  $('q').oninput=renderApps; $('q2').oninput=renderUpdates;
  $('btn-theme').onclick=async()=>{const t=document.documentElement.dataset.theme==='dark'?'light':'dark';document.documentElement.dataset.theme=t;$('btn-theme').textContent=t==='dark'?'☀️':'🌙';await post('/api/config',{config:{theme:t}});};
  // 目录旁的「打开目录」：优先打开输入框里当前写的路径（未保存也能看）
  document.querySelectorAll('[data-open-dir]').forEach(btn=>btn.onclick=async()=>{
    const src=btn.dataset.src, which=btn.dataset.openDir;
    const p = src && $(src) ? $(src).value.trim() : '';
    try{
      const r=await post('/api/open-dir',{which, path:p});
      if(!r.ok) toast('打不开目录：'+(r.message||'未知'));
    }catch(e){ toast('打不开目录：'+e.message); }
  });
  $('btn-settings').onclick=openSettings;
  function openSettings(){
    $('cfg-daily').checked=!!CFG.daily_enabled; $('cfg-time').value=CFG.daily_time||'09:00';
    $('cfg-proxy').value=CFG.proxy||''; $('cfg-token').value='';
    $('cfg-token').placeholder=CFG.token_set?'已配置 '+CFG.token+'（留空不修改）':'只读 PAT';
    $('cfg-conc').value=CFG.concurrency||4;
    $('cfg-dldir').value=CFG.download_dir||''; $('cfg-installdir').value=CFG.install_dir||'';
    const eng = CFG.downloader==='idm' ? 'cfg-dl-idm' : 'cfg-dl-builtin';
    if($(eng)) $(eng).checked=true;
    $('cfg-autoinstall').checked=!!CFG.auto_install;
    const keep = (CFG.cleanup_after_install||'keep') !== 'delete';
    if($('cfg-pkg-keep')) $('cfg-pkg-keep').checked=keep;
    if($('cfg-pkg-delete')) $('cfg-pkg-delete').checked=!keep;
    openM('m-settings');
  }
  $('cfg-save').onclick=async()=>{
    const c={daily_enabled:$('cfg-daily').checked,daily_time:$('cfg-time').value.trim()||'09:00',
      proxy:$('cfg-proxy').value.trim(),token:$('cfg-token').value.trim(),
      concurrency:parseInt($('cfg-conc').value)||4,
      download_dir:$('cfg-dldir').value.trim(),install_dir:$('cfg-installdir').value.trim(),
      downloader: ($('cfg-dl-idm')&&$('cfg-dl-idm').checked)?'idm':'builtin',
      cleanup_after_install: ($('cfg-pkg-delete')&&$('cfg-pkg-delete').checked)?'delete':'keep',
      auto_install:$('cfg-autoinstall').checked};
    await post('/api/config',{config:c});await loadCfg();closeM('m-settings');toast('设置已保存');
    const dd2=$('dl-dest'); if(dd2) dd2.textContent = CFG.download_dir||'—';
    const dt2=$('dl-target'); if(dt2) dt2.textContent = CFG.install_dir||'—';
  };
  $('btn-add').onclick=()=>openM('m-add');
  $('add-save').onclick=async()=>{
    const app={name:$('add-name').value.trim()||'未命名',owner_repo:$('add-repo').value.trim(),
      local_version:$('add-ver').value.trim(),group:$('add-group').value.trim()||'实用工具',
      tags:$('add-tags').value.split(',').map(s=>s.trim()).filter(Boolean),local_path:$('add-path').value.trim()};
    await post('/api/apps',{app});['add-name','add-repo','add-ver','add-tags','add-path'].forEach(i=>$(i).value='');
    await loadAll();closeM('m-add');toast('已添加');
  };
  $('btn-manage-groups').onclick=()=>{$('grp-text').value=GROUPS.join('\n');openM('m-groups');};
  $('grp-save').onclick=async()=>{
    const g=$('grp-text').value.split('\n').map(s=>s.trim()).filter(Boolean);
    await put('/api/groups',{groups:g});GROUPS=g;await loadAll();closeM('m-groups');toast('分组已保存');
  };
  $('btn-import').onclick=()=>openM('m-import');
  $('imp-save').onclick=async()=>{try{const arr=JSON.parse($('imp-text').value);const d=await post('/api/import',{apps:arr});await loadAll();closeM('m-import');toast('已导入 '+d.added+' 个');}catch(e){toast('JSON 错误：'+e.message);}};
  $('btn-export').onclick=async()=>{const d=await api('/api/export');const b=new Blob([JSON.stringify(d,null,2)],{type:'application/json'});const a=document.createElement('a');a.href=URL.createObjectURL(b);a.download='updatehub-apps-'+new Date().toISOString().slice(0,10)+'.json';a.click();toast('已导出');};

  // GitHub 地址下载
  $('btn-resolve').onclick=async()=>{
    const url=$('gh-url').value.trim();if(!url){toast('请输入 GitHub 地址');return;}
    toast('解析中...');const d=await post('/api/resolve',{url});
    if(!d.ok){toast('解析失败：'+(d.error||'未知'));return;}
    PREVIEW=d;
    const a=d.asset;
    $('dl-preview').classList.add('show');
    $('dl-preview').innerHTML=`✅ 仓库 <b>${esc(d.repo)}</b> ｜ 版本 <b>${esc(d.release.tag)}</b> ｜ 推荐资产 <b>${esc(a?a.name:'无')}</b>${a?` (${(a.size/1048576).toFixed(1)} MB)`:''}`;
    toast('解析完成');
  };
  $('btn-gh-download').onclick=async()=>{
    if(!PREVIEW){toast('请先解析地址');return;}
    const a=PREVIEW.asset;if(!a){toast('没有可下载的 Windows 资产');return;}
    const dest=CFG.download_dir||'D:\\Program Files\\UpdateHub Downloads';
    const d=await post('/api/download',{url:a.url,filename:a.name,dest,auto_install:false});
    if(d.ok){TASKS.unshift(d.task);renderTasks();toast('已开始'+(d.task&&d.task.engine==='idm'?' IDM':'内置')+'下载');setTimeout(pollTasks,800);}else toast('失败：'+d.error);
  };

  const clr=$('btn-clear-tasks');
  if(clr) clr.onclick=async()=>{
    if(!confirm('清空下载列表？\n进行中的任务会保留，已下载的安装包文件不会被删除。')) return;
    try{
      const r=await post('/api/tasks-clear',{});
      toast(r.message||'已清空'); await refreshTasks();
    }catch(e){ toast('失败：'+e.message); }
  };
  const rlgo=$('rl-go'); if(rlgo) rlgo.onclick=()=>$('btn-settings').click();
  document.querySelectorAll('[data-close]').forEach(el=>el.onclick=()=>closeM(el.dataset.close));
  document.querySelectorAll('.mask').forEach(m=>m.onclick=e=>{if(e.target===m)m.classList.remove('show');});
});

// 心跳：窗口模式下页面关掉后，后台进程据此自动退出
(function heartbeat(){
  const ping=()=>{ fetch('/api/ping').catch(()=>{}); };
  ping();
  setInterval(ping,5000);
})();
