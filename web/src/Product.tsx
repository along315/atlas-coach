import { useEffect, useRef, useState, type ChangeEvent, type FormEvent, type MouseEvent } from "react";
import { ArrowRight, BookOpen, ChevronRight, ClipboardList, CloudDownload, FileCheck2, GraduationCap, History, RefreshCw, Search, ShieldCheck, Target, Undo2, type LucideIcon } from "lucide-react";
import { api, type User } from "./api";
import CoachShell from "./CoachShell";
import CoachPlan, { difficultyNames, explain, Origin, Pager, pageSize, time, type Catalog, type Source } from "./CoachPlan";
import { ProductPicker, IndexPanel } from "./CoachCatalog";
import LocalSources from "./LocalSources";
import CoachExam, { ExamStatus, type Exam, type Summary } from "./CoachExam";
import "./atlas.css";
import "./product.css";

type Page = "实战训练" | "我的答卷" | "主管复核" | "题源管理";
type HistoryPage = { items: Summary[]; total: number };
type CatalogProps = {
  user: User; productId: string;
  catalog: Catalog; offset: number; reload: (start: number) => Promise<void>;
  loading: boolean; onBusy: (value: boolean) => void;
};
type HistoryProps = { review: boolean; onOpen: (exam: Exam, warning: string) => void; onBusy: (value: boolean) => void };

/** 按登录身份提供训练、答卷、复核与来源工作区。参数 user 为 User 对象，返回应用 React 元素，无外抛异常。 */
export default function Product({ user }: { user: User }) {
  const allowed = ["admin", "reviewer", "operator", "agent"].includes(user.role);
  const supervisor = ["admin", "reviewer"].includes(user.role);
  const manager = supervisor || user.role === "operator";
  const pages: [Page, LucideIcon][] = [["实战训练", GraduationCap], ["我的答卷", History]];
  if (supervisor) pages.push(["主管复核", ShieldCheck]);
  if (manager) pages.push(["题源管理", BookOpen]);
  const [page, setPage] = useState<Page>("实战训练");
  const [exam, setExam] = useState<Exam>();
  const [warning, setWarning] = useState("");
  const [catalog, setCatalog] = useState<Catalog>();
  const [productId, setProductId] = useState("");
  const [menuReady, setMenuReady] = useState(false);
  const [menuRevision, setMenuRevision] = useState(0);
  const [offset, setOffset] = useState(0);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [dirty, setDirty] = useState(false);
  const [pending, setPending] = useState<Page>();
  const serial = useRef(0);

  /** 按数值偏移 start 和可选商品编号 target 读取审核目录，返回 Promise<void>，请求错误显示在页面内。 */
  async function readCatalog(start: number, target = productId) {
    if (!target) return;
    const id = ++serial.current;
    setLoading(true);
    setError("");
    try {
      const result = await api<Catalog>(`/api/sources?product_id=${encodeURIComponent(target)}&limit=${pageSize}&offset=${start}`);
      if (serial.current === id) {
        setCatalog(result);
        setOffset(start);
        setMenuRevision(id);
      }
    } catch (reason) {
      if (serial.current === id) {
        setError(explain(reason));
        setCatalog(undefined);
      }
    } finally {
      if (serial.current === id) setLoading(false);
    }
  }

  /** 重试读取当前商品。无参数和返回值，错误由目录读取函数展示。 */
  function initialize() {
    if (allowed && productId) void readCatalog(0);
  }

  /** 切换到已选商品。参数 next 为商品编号字符串，返回空，无异常。 */
  function switchProduct(next: string) {
    if (!next || next === productId || busy || loading) return;
    // 先清除旧商品页面，防止慢请求期间误将旧表单或组卷计划提交给新商品。
    setCatalog(undefined);
    setProductId(next);
    void readCatalog(0, next);
  }

  /** 保存或交卷后撤销旧的放弃确认。无参数、返回值和异常。 */
  function clearDiscard() {
    if (!dirty) setPending(undefined);
  }
  useEffect(clearDiscard, [dirty]);

  /** 释放当前答卷并回到目标菜单。参数 next 为 Page 名，返回空，无异常。 */
  function leave(next: Page) {
    setPage(next);
    setPending(undefined);
    setDirty(false);
    setExam(undefined);
    if (next === "题源管理" || next === "实战训练") void readCatalog(0);
    window.scrollTo(0, 0);
  }
  /** 阻止写入中离开，并在丢弃答案前等待用户选择。参数 next 为 Page，返回空，无异常。 */
  function visit(next: Page) {
    if (busy) return;
    if (dirty) setPending(next);
    else leave(next);
  }
  /** 返回相应范围的答卷列表。无参数、返回值或异常。 */
  function back() {
    visit(page === "主管复核" ? page : "我的答卷");
    window.scrollTo(0, 0);
  }
  /** 取消跳转并保留编辑。无参数、返回值或异常。 */
  function cancel() { setPending(undefined); }
  /** 明确放弃本地编辑后切页。无参数、返回值或异常。 */
  function discard() { if (pending) leave(pending); }
  /** 打开答卷。参数 data 为 Exam 快照，notice 为提示字符串，无返回值或异常。 */
  function open(data: Exam, notice: string) {
    setWarning(notice);
    setExam(data);
    window.scrollTo(0, 0);
  }

  /** 从空库直接开始备课。无参数、返回值或异常。 */
  function prepare() { visit("题源管理"); }
  const mode = exam?.model_mode ?? catalog?.model_mode;
  return <CoachShell<Page> user={user} pages={allowed ? pages : []} current={page} onVisit={visit}
    mode={mode ? mode === "local" ? "本地规则" : mode === "cli" ? "本地 CLI" : mode === "appkey" ? "AppKey" : "模型网关" : ""}>
    {!allowed ? <p className="notice warning">当前账号没有销售训练权限，请使用学员、运营或主管账号登录。</p> :
      exam ? <>
        {pending && <div className="notice warning between" role="alert">有尚未保存的回答。
          <div className="actions"><button onClick={cancel}>继续作答</button>
            <button onClick={discard} disabled={busy}>放弃修改并离开</button></div></div>}
        <CoachExam initial={exam} warning={warning} supervisor={supervisor} onBack={back} onDirty={setDirty} onBusy={setBusy} />
      </> : <>
        <div className="page-head">
          <div><h1>{page}</h1><p>{page === "实战训练" ? "选择销售场景，用自己的话回应客户，交卷后查看逐项反馈。" :
            page === "我的答卷" ? "继续未完成的训练，或回看每次回答与评分依据。" :
            page === "主管复核" ? "查看本店已提交的答卷，核对评分依据并记录校准意见。" :
            "维护本店的审核文章和片段，查看每条题源的发布版本。"}</p></div>

        </div>
        {(page === "实战训练" || page === "题源管理") && <ProductPicker current={productId} manager={manager}
          disabled={busy || loading} revision={menuRevision} select={switchProduct} refreshSources={initialize} ready={setMenuReady} />}
        {page === "我的答卷" || page === "主管复核" ?
          <ExamList key={page} review={page === "主管复核"} onOpen={open} onBusy={setBusy} /> :
          error ? <div className="notice danger between" role="alert">{error}<button onClick={initialize}>重试</button></div> :
          !productId && menuReady ? <section className="panel empty"><BookOpen /><h2>尚未选择可用商品</h2>
            <p>{manager ? "输入商品编号并切换，可新建题源或同步已审核知识。" : "请选择有可用题源的商品，或联系运营准备资料。"}</p>
            {manager && page !== "题源管理" && <button onClick={prepare}>前往题源管理</button>}</section> :
          !catalog ? <p className="loading">读取审核题源中…</p> : catalog.production && catalog.sample ?
          <p className="notice danger">生产环境禁止使用演示题源，请切换商品。</p> : page === "题源管理" ?
          <SourceLibrary key={productId} user={user} productId={productId} catalog={catalog} offset={offset} loading={loading} reload={readCatalog} onBusy={setBusy} /> :
          catalog.production && (catalog.model_mode === "local" || catalog.retrieval_mode !== "semantic") ?
          <p className="notice danger" role="alert">正式考核的模型或语义检索未就绪，请联系管理员。</p> :
          !catalog.scenes.length ? <section className="panel empty"><BookOpen /><h2>该商品暂无可用题源</h2>
            {manager ? <button onClick={prepare}>前往题源管理</button> : <p>请选择其他商品或联系运营。</p>}</section> :
          <CoachPlan key={productId} productId={productId} catalog={catalog} onCreate={open} onBusy={setBusy} />}
      </>}
  </CoachShell>;
}

/** 分页展示学员或主管可见范围。参数 props 为 HistoryProps 列表类型及打开回调，返回筛选与答卷列表，无外抛异常。 */
function ExamList({ review, onOpen, onBusy }: HistoryProps) {
  const [offset, setOffset] = useState(0);
  const [data, setData] = useState<HistoryPage>();
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const [term, setTerm] = useState("");
  const [state, setState] = useState("");
  const serial = useRef(0);

  /** 获取答卷摘要。参数 start 为数字偏移，返回 Promise<void>，失败提示重试。 */
  async function read(start: number) {
    const request = ++serial.current;
    setLoading(true);
    setError("");
    try {
      const result = await api<HistoryPage>(`/api/exams?scope=${review ? "review" : "mine"}&limit=${pageSize}&offset=${start}`);
      if (serial.current === request) {
        setData(result);
        setOffset(start);
      }
    } catch (reason) {
      if (serial.current === request) setError(explain(reason));
    } finally {
      if (serial.current === request) setLoading(false);
    }
  }
  /** 刷新当前页。无参数和返回值，读取异常内部处理。 */
  function refresh() { void read(offset); }
  useEffect(refresh, [review]);

  /** 按标识查询授权详情。参数 event 为行内按钮事件，返回 Promise<void>，失败留在列表。 */
  async function open(event: MouseEvent<HTMLButtonElement>) {
    setLoading(true);
    setError("");
    onBusy(true);
    try {
      const detail = await api<Exam>("/api/exams/" + event.currentTarget.value);
      onOpen(detail, "");
    } catch (reason) {
      setError(explain(reason));
    } finally {
      setLoading(false);
      onBusy(false);
    }
  }
  /** 更新本页筛选条件。参数 event 为搜索框或选择事件，返回空，无异常。 */
  function filter(event: ChangeEvent<HTMLInputElement | HTMLSelectElement>) {
    if (event.target.name === "term") setTerm(event.target.value);
    else setState(event.target.value);
  }
  const rows = [];
  for (const item of data?.items ?? []) {
    if (state && item.status !== state) continue;
    if (!([item.student, item.goal, item.id, item.product_id].join(" ")).toLowerCase().includes(term.trim().toLowerCase())) continue;
    rows.push(<div key={item.id} className="coach-exam-row">
      <div className="coach-goal"><div className="actions"><ExamStatus status={item.status} />
        <small>{difficultyNames[item.difficulty]} · {item.question_count} 题 · V{item.version}</small></div>
        <strong>{item.goal}</strong>
        <small>{item.product_id || "未登记商品"} · {item.sample ? "演示练习" : item.assessment ? "正式考核" : "训练练习"}</small>
        <small>{item.student}　·　{time(item.submitted_at ?? item.created_at)}</small></div>
      <div className="coach-result"><b>{item.score == null ? "—" : item.score + " 分"}</b>
        {item.original_score != null && <small>首评 {item.original_score}</small>}</div>
      <button onClick={open} disabled={loading} value={item.id}>{item.status === "draft" ? "继续作答" : review ? "查看复核" : "查看答卷"}<ChevronRight /></button>
    </div>);
  }
  return <section className="panel">
    <div className="panel-head"><h2>{review ? <FileCheck2 /> : <ClipboardList />}{review ? "已交答卷" : "训练记录"} {data && "· " + data.total}</h2>
      <div className="actions">
        <div className="search"><Search /><input aria-label="搜索本页答卷" name="term" placeholder="本页目标、商品、学员或答卷号" value={term} onChange={filter} /></div>
        <select aria-label="本页答卷状态" value={state} onChange={filter}><option value="">本页全部状态</option>
          {!review && <option value="draft">作答中</option>}<option value="submitted">待评分</option><option value="graded">已评分</option><option value="reviewed">已复核</option></select>
        <button onClick={refresh} disabled={loading}><RefreshCw />刷新</button>
      </div>
    </div>
    {error && <p className="notice danger" role="alert">{error}</p>}
    {loading && <p role="status" className="loading">正在读取答卷…</p>}
    {data && !loading && (rows.length ? rows : <div className="empty"><Target />
      {data.total ? "本页没有匹配的答卷。" : review ? "本店还没有已提交的答卷。" : "还没有答卷。前往实战训练开始第一次练习。"}</div>)}
    {data && <Pager offset={offset} total={data.total} load={read} busy={loading} />}
  </section>;
}

/** 管理同步、同版本撤回和分页。参数 props 为 CatalogProps 来源与加载状态，返回题源列表，无外抛异常。 */
function SourceLibrary({ user, productId, catalog, offset, loading, reload, onBusy }: CatalogProps) {
  const [term, setTerm] = useState("");
  const [query, setQuery] = useState("");
  const [state, setState] = useState("");
  const [selected, setSelected] = useState<Source>();
  const [sync, setSync] = useState(false);
  const [busy, setBusy] = useState(false);
  const [info, setInfo] = useState("");
  const [error, setError] = useState("");
  const [publishing, setPublishing] = useState(false);
  const locked = loading || busy || publishing;

  /** 根据布尔参数 value 同步冻结目录操作与导航，返回空值，无异常。 */
  function localBusy(value: boolean) {
    setPublishing(value);
    onBusy(value);
  }

  /** 编辑关键词或状态。参数 event 为输入或筛选事件，无返回值或异常。 */
  function edit(event: ChangeEvent<HTMLInputElement | HTMLSelectElement>) {
    const { name, value } = event.target;
    if (name === "term") setTerm(value);
    if (name === "status") setState(value);
    if (name === "query") {
      setQuery(value);
      setSync(false);
    }
  }
  /** 清除确认选择。无参数、返回值或异常。 */
  function cancel() {
    setSelected(undefined);
    setSync(false);
    setError("");
  }
  /** 明确同步范围后等待确认。参数 event 为表单事件，无返回值或异常。 */
  function prepareSync(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError("");
    setInfo("");
    setSelected(undefined);
    setSync(true);
  }
  /** 定位需要撤回的版本。参数 event 为按钮事件，无返回值或异常。 */
  function prepareWithdraw(event: MouseEvent<HTMLButtonElement>) {
    setError("");
    setInfo("");
    setSync(false);
    setSelected(catalog.items[Number(event.currentTarget.value)]);
    document.getElementById("coach-source-panel")?.scrollIntoView({ block: "start" });
  }
  /** 翻页后清除旧页操作对象。参数 n 为数字偏移，无返回值，加载异常由上层处理。 */
  function turn(n: number) {
    cancel();
    void reload(n);
  }
  /** 回读当前目录。无参数和返回值，加载异常由上层处理。 */
  function refresh() { turn(offset); }
  /** 执行已确认的题源变动。无参数，返回 Promise<void>，失败保留确认区和错误。 */
  async function commit() {
    if (locked || (!selected && !sync)) return;
    setBusy(true);
    onBusy(true);
    setError("");
    setInfo("");
    try {
      if (selected) {
        await api<Source>("/api/sources/" + selected.id + "/withdraw", { method: "POST", body: JSON.stringify({ version: selected.version }) });
        setInfo(selected.title + " · V" + selected.version + " 已撤回");
      } else {
        const result = await api<{ received: number; changed: number; retired_rows: number }>("/api/sources/sync", {
          method: "POST", body: JSON.stringify({ product_id: productId, q: query.trim() }),
        });
        setInfo(`已接收 ${result.received} 篇，变更 ${result.changed} 篇，停用 ${result.retired_rows} 条题源。`);
      }
      cancel();
      await reload(0);
    } catch (reason) {
      setError(explain(reason));
    } finally {
      setBusy(false);
      onBusy(false);
    }
  }
  const rows = [];
  for (const [i, item] of catalog.items.entries()) {
    if (state && (state === "active") !== item.active) continue;
    const fields = [item.title, item.id, item.source, item.knowledge_id, item.article_id, item.chunk_id, item.source_version];
    if (!fields.join(" ").toLowerCase().includes(term.trim().toLowerCase())) continue;
    rows.push(<div key={item.id} className="coach-source-row"><div>
      <Origin source={item} /><small>{item.source} · {Math.round(item.confidence * 100)}% 置信度</small></div>
      <span className={item.active ? "badge success" : "badge neutral"}>{item.active ? "可用" : "已停用"}</span>
      {item.active && <button className="small" value={i} disabled={locked} onClick={prepareWithdraw}><Undo2 />撤回</button>}
    </div>);
  }
  return <>
    {catalog.sample && <p className="notice warning">该商品包含演示题源，仅用于练习。</p>}
    {catalog.mode === "local" && <LocalSources productId={productId} production={catalog.production} user={user} reload={reload}
      disabled={locked || sync || !!selected} onBusy={localBusy} />}
    <IndexPanel productId={productId} catalog={catalog} disabled={locked || sync || !!selected} lock={localBusy} />
    <form className="panel between coach-sync" onSubmit={prepareSync}>
      <div><h2>同步审核知识</h2><small>从对话数据工坊获取已发布资料</small></div>
      <div className="actions"><input name="query" aria-label="同步关键词" placeholder="关键词，留空同步全部" value={query} onChange={edit} maxLength={100} disabled={locked} />
        <button className="primary" disabled={locked}><CloudDownload />同步题源</button></div>
    </form>
    <section className="panel" id="coach-source-panel">
      <div className="panel-head"><h2><BookOpen />题源目录 · {catalog.total}</h2>
        <span className="badge info">{catalog.mode === "local" ? "本地审核库" : "对话数据工坊"} · {productId}</span>
        <div className="actions">
          <div className="search"><Search /><input name="term" aria-label="搜索本页题源" placeholder="本页场景、来源或编号" value={term} onChange={edit} /></div>
          <select name="status" aria-label="本页题源状态" value={state} onChange={edit}><option value="">本页全部状态</option>
            <option value="active">可用</option><option value="inactive">已停用</option></select>
          <button onClick={refresh} disabled={locked}><RefreshCw />刷新</button>
        </div>
      </div>
      {error && <p role="alert" className="notice danger">{error}</p>}
      {info && <p role="status" className="notice success">{info}</p>}
      {(selected || sync) && <div className="notice warning between">
        <p>{selected ? `将撤回「${selected.title}」V${selected.version} 及同一发布版本的关联文章和片段。` :
          (catalog.mode === "local" ? "同步成功后将切换到对话数据工坊题源。 " : "") +
          (query.trim() ? "仅同步匹配「" + query.trim() + "」的审核文章。" : "完整同步将停用源端已撤回的资料。")}</p>
        <div className="actions"><button onClick={cancel} disabled={locked}>取消</button>
          <button className={selected ? "danger" : "primary"} disabled={locked} onClick={commit}>
            {busy ? "处理中…" : selected ? "确认撤回" : "确认同步"}<ArrowRight /></button></div>
      </div>}
      {loading ? <p role="status" className="loading">读取题源中…</p> : rows.length ? rows : <p className="empty">本页暂无符合条件的题源。</p>}
      <Pager offset={offset} total={catalog.total} load={turn} busy={locked} />
    </section>
  </>;
}
