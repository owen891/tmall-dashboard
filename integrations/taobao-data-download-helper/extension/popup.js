const $=(id)=>document.getElementById(id);
const FLOW={store:{type:"RUN_FLOW",flow:"sycm_store_download",label:"店铺经营日报"},product:{type:"START_PRODUCT_DOWNLOAD_CURRENT_PAGE",label:"商品数据"},scene:{type:"RUN_FLOW",flow:"alimama_paid_download",urlTemplate:"https://one.alimama.com/index.html#!/report/account?rptType=account&isRequestedQztDefaultSet=1&startTime={date}&endTime={date}",label:"营销场景报表"},item:{type:"RUN_FLOW",flow:"alimama_item_download",urlTemplate:"https://one.alimama.com/index.html#!/report/item_promotion?rptType=item_promotion&isRequestedQztDefaultSet=1&startTime={date}&endTime={date}",label:"商品推广报表"},content:{type:"RUN_FLOW",flow:"alimama_content_download",urlTemplate:"https://one.alimama.com/index.html#!/report/other_promotion?rptType=other_promotion&bizCodeIn=%5B%22onebpShortVideo%22%5D&startTime={date}&endTime={date}",label:"内容推广明细"}};
FLOW.taoke={type:"RUN_FLOW",flow:"taoke_overview_download",label:"淘宝联盟推广概览"};
function isoDate(date){const offset=date.getTimezoneOffset()*60000;return new Date(date.getTime()-offset).toISOString().slice(0,10)}
function range(){const start=$("startDate").value,end=$("endDate").value||start;if(!start||!end||start>end)throw new Error("请选择有效的开始和结束日期");if(end>=isoDate(new Date()))throw new Error("官方历史报表只能选择今天之前的日期");return{start,end}}
function datesBetween(start,end){const dates=[],cursor=new Date(`${start}T12:00:00`),finish=new Date(`${end}T12:00:00`);while(cursor<=finish){dates.push(isoDate(cursor));cursor.setDate(cursor.getDate()+1)}return dates}
async function message(payload){const result=await chrome.runtime.sendMessage(payload);if(!result?.ok)throw new Error(result?.reason||"任务未完成");return result}
function setStatus(text,error=false){$("status").textContent=text;$("status").classList.toggle("error",error)}
async function persistShop(){const shopIdentity=$("shopIdentity").value.trim();if(!shopIdentity)throw new Error("请填写店铺名称");await message({type:"SET_SHOP_IDENTITY",shopIdentity})}
async function runOne(kind){const config=FLOW[kind];await persistShop();const selectedRange=range();const reportRange=kind==="store"?{start:selectedRange.end,end:selectedRange.end}:selectedRange;setStatus(`正在下载：${config.label}`);const payload={type:config.type,range:reportRange};if(config.flow)payload.flow=config.flow;if(config.urlTemplate)payload.urlTemplate=config.urlTemplate;if(["scene","item","content"].includes(kind))payload.force=true;await message(payload);setStatus(`${config.label}已完成`);await loadLogs()}
function schedulePayload(){return{enabled:$("scheduleEnabled").checked,time:$("scheduleTime").value||"09:30",afternoonTime:$("afternoonScheduleTime").value||"14:30",includeStoreReport:$("scheduleIncludeStoreReport").checked,includeProductReport:$("scheduleIncludeProductReport").checked,includeSceneReport:$("scheduleIncludeSceneReport").checked,includeItemReport:$("scheduleIncludeItemReport").checked,includeContentReport:$("scheduleIncludeContentReport").checked,includeTaokeReport:$("scheduleIncludeTaokeReport").checked}}
function applySchedule(value={}){$("scheduleEnabled").checked=Boolean(value.enabled);$("scheduleTime").value=value.time||"09:30";$("afternoonScheduleTime").value=value.afternoonTime||"14:30";$("scheduleIncludeStoreReport").checked=value.includeStoreReport!==false;$("scheduleIncludeProductReport").checked=value.includeProductReport!==false;$("scheduleIncludeSceneReport").checked=Boolean(value.includeSceneReport);$("scheduleIncludeItemReport").checked=Boolean(value.includeItemReport);$("scheduleIncludeContentReport").checked=Boolean(value.includeContentReport);$("scheduleIncludeTaokeReport").checked=Boolean(value.includeTaokeReport)}
async function saveSchedule(){await persistShop();await message({type:"SET_COLLECTION_SCHEDULE",schedule:schedulePayload()});setStatus("定时设置已保存");await loadLogs()}
async function runBackfill(){await persistShop();const selectedRange=range(),dates=datesBetween(selectedRange.start,selectedRange.end);if(dates.length>31)throw new Error("单次补采最多选择 31 天");const selected=[...document.querySelectorAll("#backfillReports input:checked")].map((item)=>item.value);if(!selected.length)throw new Error("请至少选择一项报表");const plan={storeDaily:[],productDaily:[],paidScene:[],paidItem:[],paidContent:[],taokeOverview:[]};for(const key of selected)plan[key]=dates;setStatus(`正在补采 ${dates.length} 天、${selected.length} 类报表`);const result=await message({type:"RUN_COLLECTION_BACKFILL",range:selectedRange,plan});setStatus(`历史补采完成：成功 ${result.success} 项`);await loadLogs()}
async function loadLogs(){const saved=await chrome.storage.local.get(["collectorLogs","shopIdentity","collectorPaused"]);$("logs").textContent=(saved.collectorLogs||[]).slice(0,20).join("\n")||"暂无日志";$("shopIdentity").value=saved.shopIdentity||"";$("paused").checked=Boolean(saved.collectorPaused)}
const DEFAULT_DASHBOARD_EXPORT_ROOT="tmall_data";
function dashboardRootValue(){(($("dashboardExportRoot").value||"").trim()||DEFAULT_DASHBOARD_EXPORT_ROOT).replace(/\\/g,"/").replace(/\/+$/,"")}
function contract(){return window.TmallDashboardContract||null}
function reportLayouts(){return(window.TmallReportPaths&&window.TmallReportPaths.REPORT_LAYOUTS)||{}}
function dashboardScanConfig(){const module=contract();if(module)return module.scanConfig(dashboardRootValue());const root=dashboardRootValue();return Object.entries(reportLayouts()).map(([report,layout])=>({report,source_type:layout.sourceType,folder:`${root}/${layout.folder}`,file_pattern:"*"}))}
async function renderContract(){const module=contract();const badge=$("contractBadge"),line=$("contractLine"),copy=$("copyDashboardExport");if(!module){badge.textContent="契约缺失";line.textContent="未加载 dashboard-contract.js，扫描配置已禁用";copy.disabled=true;return}const check=module.selfCheck();badge.textContent=check.ok?`v${check.version} · ${check.count}/${check.count}`:"契约不一致";line.textContent=check.ok?`${module.summary()}：报表目录与路径模块一致`:`自检失败：${check.problems.join("；")}`;if(!check.ok){copy.disabled=true;setStatus("对接契约自检失败，请先修 report-paths.js",true)}}
function renderDashboardPaths(){const root=dashboardRootValue();const lines=Object.entries(reportLayouts()).map(([report,layout])=>`${root}/${layout.folder}`);$("dashboardPaths").textContent=lines.join("\n")||"路径模块未加载"}
async function loadDashboardExport(){const result=await chrome.runtime.sendMessage({type:"GET_DASHBOARD_EXPORT"});if(!result?.ok)throw new Error(result?.reason||"无法读取仪表盘对接设置");$("dashboardExportEnabled").checked=result.enabled!==false;$("dashboardExportRoot").value=result.root||DEFAULT_DASHBOARD_EXPORT_ROOT;renderDashboardPaths()}
async function saveDashboardExport(){const result=await message({type:"SET_DASHBOARD_EXPORT",enabled:$("dashboardExportEnabled").checked,root:dashboardRootValue()});$("dashboardExportRoot").value=result.root;renderDashboardPaths();setStatus(`仪表盘对接已保存：${result.enabled?result.root:"已关闭"}`)}
async function copyDashboardExport(){const payload=JSON.stringify(dashboardScanConfig(),null,2);try{await navigator.clipboard.writeText(payload)}catch(error){const area=document.createElement("textarea");area.value=payload;document.body.appendChild(area);area.select();const copied=document.execCommand("copy");area.remove();if(!copied)throw new Error("浏览器未允许复制")}setStatus("扫描配置已复制，可粘贴到仪表盘扫描任务")}
async function init(){
  const yesterday=new Date();
  yesterday.setDate(yesterday.getDate()-1);
  $("startDate").value=isoDate(yesterday);
  $("endDate").value=isoDate(yesterday);
  renderDashboardPaths();
  await renderContract();
  await loadDashboardExport();
  applySchedule(await chrome.runtime.sendMessage({type:"GET_COLLECTION_SCHEDULE"}));
  await loadLogs();
}
document.querySelectorAll("[data-run]").forEach((button)=>button.addEventListener("click",()=>runOne(button.dataset.run).catch((error)=>setStatus(error.message,true))));
$("saveSchedule").addEventListener("click",()=>saveSchedule().catch((error)=>setStatus(error.message,true)));
$("runScheduleNow").addEventListener("click",()=>{persistShop().then(()=>message({type:"RUN_SCHEDULED_COLLECTION"})).then(()=>loadLogs()).then(()=>setStatus("手动定时任务已完成")).catch((error)=>setStatus(error.message,true))});
$("runBackfill").addEventListener("click",()=>runBackfill().catch((error)=>setStatus(error.message,true)));
$("paused").addEventListener("change",(event)=>{message({type:"SET_COLLECTOR_PAUSED",paused:event.target.checked}).then(()=>loadLogs()).catch((error)=>setStatus(error.message,true))});
$("saveDashboardExport").addEventListener("click",()=>saveDashboardExport().catch((error)=>setStatus(error.message,true)));
$("copyDashboardExport").addEventListener("click",()=>copyDashboardExport().catch((error)=>setStatus(error.message,true)));
$("dashboardExportRoot").addEventListener("input",renderDashboardPaths);
init().catch((error)=>setStatus(error.message,true));
