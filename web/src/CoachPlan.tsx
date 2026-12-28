import { useEffect, useRef, useState, type ChangeEvent, type FormEvent, type MouseEvent } from "react";
import { ArrowRight, BookMarked, ChevronLeft, ChevronRight, FileText, Layers, ListChecks, RefreshCw, ScanSearch, Sparkles, Target, Waypoints } from "lucide-react";
import { api } from "./api";
import type { Exam } from "./CoachExam";

export type Source = {
  id: string; title: string; kind: "article" | "chunk"; scene: string; confidence: number; version: number;
  product_id: string; active: boolean; source: string; article_id: string; chunk_id: string;
  reviewer: string; published_at: string; mode: "local" | "p02"; knowledge_id: string; source_version: string;
};
export type Catalog = { items: Source[]; scenes: string[]; mode: "local" | "p02"; model_mode: "local" | "gateway" | "cli" | "appkey"; total: number };
type Metrics = { count: number; duplicate_rate: number; coverage: number; relevance: number };
export type Receipt = { call_id?: string | null; policy_version?: number | null; provider?: string | null };
export type Plan = {
  topics: string[]; rounds: { query: string; hits: number }[]; candidates: number; selected: Source[];
  mmr: Metrics; baseline: Metrics; duration_ms: number; min_confidence: number; scene: string | null;
  generation?: Receipt;
};
type PreviewProps = { productId: string; catalog: Catalog; onCreate: (exam: Exam, warning: string) => void; onBusy: (value: boolean) => void };
const goals = ["向首次出行的客户介绍远行服务包", "客户觉得价格太高，如何回应异议并推进成交？", "安抚有售后顾虑的客户，避免不当承诺"];
export const difficultyNames = { easy: "基础", medium: "进阶", hard: "挑战" };
export const pageSize = 20;
export const productId = "TRAVEL-01";

/** 格式化本地时间。参数 value 为 ISO 字符串，返回日期时间字符串，无异常。 */
export function time(value: string) {
  return new Date(value).toLocaleString("zh-CN", { hour12: false });
}

/** 将接口错误转为可读消息。参数 reason 为未知异常，返回字符串，无异常。 */
export function explain(reason: unknown) {
  return reason instanceof Error ? reason.message : "服务暂不可用，请重试。";
}

/** 显示网关实际返回的可追溯字段。参数 data 为可选 Receipt，返回回执元素或空，无异常。 */
export function RouteReceipt({ data }: { data?: Receipt }) {
  if (!data?.call_id && data?.policy_version == null && !data?.provider) return null;
  return <dl className="kv">
    {data.call_id && <><dt>调用编号</dt><dd className="mono">{data.call_id}</dd></>}
    {data.policy_version != null && <><dt>策略版本</dt><dd>V{data.policy_version}</dd></>}
    {data.provider && <><dt>模型通道</dt><dd>{data.provider === "primary" ? "主通道" : "备用通道"}</dd></>}
  </dl>;
}

/** 将比例格式化为百分数。参数 value 为 0 至 1 的数值，返回百分数字符串，无异常。 */
function percent(value: number) {
  return Number((value * 100).toFixed(2)) + "%";
}

/** 展示服务端分页控件。参数 offset、total 为起点和总量数字，load 为翻页回调，busy 为忙碌布尔值，返回元素或空，无异常。 */
export function Pager({ offset, total, load, busy }: { offset: number; total: number; load: (n: number) => void; busy: boolean }) {
  /** 请求指定页。参数 event 为按钮事件，返回空，无异常。 */
  function turn(event: MouseEvent<HTMLButtonElement>) {
    load(Number(event.currentTarget.value));
  }
  if (total <= pageSize && offset === 0) return null;
  return <div className="pagination">
    <button value={Math.max(0, offset - pageSize)} onClick={turn} disabled={busy || offset === 0}><ChevronLeft />上一页</button>
    <span>{1 + offset / pageSize} / {Math.max(1, Math.ceil(total / pageSize))}</span>
    <button value={offset + pageSize} onClick={turn} disabled={busy || offset + pageSize >= total}>下一页<ChevronRight /></button>
  </div>;
}

/** 只呈现授权来源元数据。参数 source 为 Source 快照，返回可展开的出处信息，无异常。 */
export function Origin({ source }: { source: Source }) {
  return <details className="coach-origin">
    <summary>{source.kind === "article" ? <FileText size={15} /> : <Layers size={15} />}
      {source.title} <span className="tag">V{source.version}</span></summary>
    <dl className="kv">
      <dt>审核来源</dt><dd>{source.source} · {source.mode === "local" ? "本地审核库" : "对话数据工坊"}</dd>
      <dt>知识编号</dt><dd className="mono">{source.knowledge_id}</dd><dt>来源版本</dt><dd>{source.source_version}</dd>
      <dt>文章编号</dt><dd className="mono">{source.article_id}</dd>
      <dt>片段编号</dt><dd className="mono">{source.chunk_id}</dd><dt>题源编号</dt><dd className="mono">{source.id}</dd>
      <dt>置信度</dt><dd>{percent(source.confidence)}</dd><dt>审核人</dt><dd>{source.reviewer}</dd>
      <dt>发布时间</dt><dd>{time(source.published_at)}</dd>
    </dl>
  </details>;
}

/** 显示真实选题轮次与基线。参数 plan 为 Plan 检索快照，返回计划元素，无异常。 */
export function PlanView({ plan }: { plan: Plan }) {
  const picks = [];
  const rounds = [];
  const topics = [];
  const rows = [];
  for (const topic of plan.topics) topics.push(<span key={topic} className="tag">{topic}</span>);
  for (const [index, round] of plan.rounds.entries()) {
    rounds.push(<li key={index} className="info"><strong>{round.query}</strong>　{round.hits} 条</li>);
  }
  for (const [index, item] of plan.selected.entries()) {
    picks.push(<div className="coach-pick" key={item.id}>
      <span>{String(index + 1).padStart(2, "0")}</span><Origin source={item} /><small>{percent(item.confidence)}</small>
    </div>);
  }
  for (const [name, result] of [["MMR", plan.mmr], ["Top 30", plan.baseline]] as const) {
    rows.push(<tr key={name}><th scope="row">{name}</th><td>{result.count}</td><td>{result.coverage}</td>
      <td>{percent(result.duplicate_rate)}</td><td>{percent(result.relevance)}</td></tr>);
  }
  return <div className="stack coach-plan-view">
    <div className="coach-numbers">
      <div><small>检索轮次</small><strong>{plan.rounds.length}</strong></div>
      <div><small>候选题源</small><strong>{plan.candidates}</strong></div>
      <div><small>入选题源</small><strong>{plan.selected.length}</strong></div>
    </div>
    {!!topics.length && <div className="actions"><span className="muted">主题</span>{topics}</div>}
    {picks.length > 0 && <div className="coach-picks">{picks}</div>}
    <details className="coach-method">
      <summary><Waypoints size={16} /> 检索过程与基线对比</summary>
      <div className="stack">
        <small>场景 {plan.scene || "全部"} · 最低置信度 {percent(plan.min_confidence)} · 耗时 {plan.duration_ms} ms</small>
        <ol className="timeline">{rounds}</ol>
        <div className="table-wrap"><table aria-label="组卷检索对比"><thead>
          <tr><th>策略</th><th>题数</th><th>覆盖文章</th><th>重复率</th><th>相关性</th></tr>
        </thead><tbody>{rows}</tbody></table></div>
        <p className="help">MMR 同时考虑目标相关性和题源差异。对照组从首轮前 30 条中按顺序选题。</p>
      </div>
    </details>
  </div>;
}

/** 选择训练难度并获取最新计划。参数 props 为 PreviewProps 目录和创建回调，返回组卷区，无外抛异常。 */
export default function CoachPlan({ productId: selectedProduct, catalog, onCreate, onBusy }: PreviewProps) {
  const firstGoal = selectedProduct === productId ? goals[0] : "向首次咨询的客户介绍商品和服务";
  const [goal, setGoal] = useState(firstGoal);
  const [scene, setScene] = useState("");
  const [count, setCount] = useState(3);
  const [floor, setFloor] = useState(70);
  const [difficulty, setDifficulty] = useState("medium");
  const [plan, setPlan] = useState<Plan>();
  const [previewError, setPreviewError] = useState("");
  const [createError, setCreateError] = useState("");
  const [refresh, setRefresh] = useState(0);
  const [creating, setCreating] = useState(false);
  const retry = useRef({ payload: "", id: "" });
  const eligible = goal.trim().length > 0;
  const body = JSON.stringify({ product_id: selectedProduct, goal: goal.trim(), scene: scene || null, count, min_confidence: floor / 100 });

  /** 输入稳定后预览，清除过期结果以免按旧计划组卷。无参数，返回清理函数或空，无异常。 */
  function preview() {
    setPlan(undefined);
    setPreviewError("");
    setCreateError("");
    if (!eligible) return;
    const controller = new AbortController();
    /** 执行计划请求。无参数，返回 Promise<void>，忽略被取消的请求。 */
    async function load() {
      try {
        const data = await api<Plan>("/api/plan", { method: "POST", body, signal: controller.signal });
        if (!controller.signal.aborted) setPlan(data);
      } catch (reason) {
        if (!controller.signal.aborted) setPreviewError(explain(reason));
      }
    }
    const timer = window.setTimeout(load, 330);
    /** 切换条件时取消旧请求。无参数、返回值或异常。 */
    return function cancel() {
      window.clearTimeout(timer);
      controller.abort();
    };
  }
  useEffect(preview, [body, refresh, eligible]);

  /** 重试预览。无参数、返回值或异常。 */
  function reload() { setRefresh(refresh + 1); }
  /** 修改条件。参数 event 为表单控件事件，返回空，无异常。 */
  function edit(event: ChangeEvent<HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement>) {
    const { name, value } = event.currentTarget;
    if (name === "goal") setGoal(value);
    if (name === "scene") setScene(value);
    if (name === "floor") setFloor(Number(value));
    if (name === "difficulty") setDifficulty(value);
    if (name === "count") setCount(Number(value));
  }
  /** 使用一个可编辑的训练目标。参数 event 为按钮点击事件，返回空，无异常。 */
  function suggest(event: MouseEvent<HTMLButtonElement>) {
    setGoal(event.currentTarget.value);
  }
  /** 以可重试的请求号创建答卷并回读。参数 event 为表单事件，返回 Promise<void>，异常保留在组卷页。 */
  async function create(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!eligible || creating || !plan || plan.selected.length < count) return;
    setCreating(true);
    onBusy(true);
    setCreateError("");
    const payload = body + difficulty;
    if (retry.current.payload !== payload) {
      retry.current = { payload, id: Array.from(crypto.getRandomValues(new Uint32Array(4))).join("-") };
    }
    try {
      const saved = await api<Exam>("/api/exams", {
        method: "POST", body: JSON.stringify({ ...JSON.parse(body), difficulty, request_id: retry.current.id }),
      });
      // 组卷已经成功时，即使二次读取失败也不自动发起第二次组卷。
      try {
        onCreate(await api<Exam>("/api/exams/" + saved.id), "");
      } catch (reason) {
        onCreate(saved, "试卷已创建，回读失败，请刷新答卷。 " + explain(reason));
      }
    } catch (reason) {
      setCreateError(explain(reason));
    } finally {
      onBusy(false);
      setCreating(false);
    }
  }

  const options = [];
  const counts = [];
  for (const name of catalog.scenes) options.push(<option key={name}>{name}</option>);
  for (let i = 1; i <= 10; i++) counts.push(<option value={i} key={i}>{i} 题</option>);
  return <form className="coach-planner" onSubmit={create}>
    <section className="panel">
      <div className="panel-head"><h2><Target />训练目标</h2><span className="badge neutral">{selectedProduct === productId ? "远行服务包" : selectedProduct}</span></div>
      <fieldset className="stack coach-settings" disabled={creating}>
        <label className="field"><span className="between">想练习什么？<small>{goal.length} / 300</small></span>
          <textarea name="goal" required maxLength={300} value={goal} rows={3} onChange={edit} placeholder="描述想要解决的客户问题" />
        </label>
        <div className="actions coach-presets">
          <button type="button" onClick={suggest} value={firstGoal}>商品介绍</button>
          <button type="button" onClick={suggest} value={goals[1]}>报价异议</button>
          <button type="button" onClick={suggest} value={goals[2]}>售后安抚</button>
        </div>
        <div className="coach-pair"><label className="field">题源场景<select name="scene" onChange={edit} value={scene}>
          <option value="">全部场景</option>{options}</select></label>
          <label className="field">题目数量<select name="count" value={count} onChange={edit}>{counts}</select></label>
        </div>
        <label className="field"><span className="between">最低置信度<strong>{floor}%</strong></span>
          <input type="range" name="floor" min={0} max={100} step={1} value={floor} onChange={edit} aria-valuetext={floor + "%"} />
        </label>
        <fieldset className="options coach-levels"><legend>训练难度</legend>
          <label><input type="radio" name="difficulty" value="easy" checked={difficulty === "easy"} onChange={edit} /><strong>基础</strong><small>直接回应核心问题</small></label>
          <label><input type="radio" name="difficulty" value="medium" checked={difficulty === "medium"} onChange={edit} /><strong>进阶</strong><small>澄清需求，提出下一步</small></label>
          <label><input type="radio" name="difficulty" value="hard" checked={difficulty === "hard"} onChange={edit} /><strong>挑战</strong><small>化解顾虑，说明承诺边界</small></label>
        </fieldset>
      </fieldset>
    </section>
    <section className="panel coach-preview">
      <div className="panel-head"><h2><ScanSearch />组卷预览</h2>
        <button className="small" type="button" onClick={reload} disabled={creating || !eligible}><RefreshCw />重新预览</button></div>
      <div className="coach-preview-title"><div><small>{catalog.mode === "local" ? "本地审核库" : "对话数据工坊"} · {selectedProduct}</small>
        <h3>{difficultyNames[difficulty as keyof typeof difficultyNames]}实战 · {count} 道开放题</h3></div><BookMarked size={35} /></div>
      {!eligible ? <p className="empty">填写训练目标后自动预览。</p> : previewError ? <p className="notice danger" role="alert">{previewError}</p>
        : plan ? <PlanView plan={plan} /> : <p className="loading" role="status"><Sparkles size={16} /> 正在检索审核题源…</p>}
      {plan && plan.selected.length < count && <p className="notice warning" role="alert">符合条件的题源只有 {plan.selected.length} 条。请减少题量或放宽筛选条件。</p>}
      {createError && <p className="notice danger" role="alert">{createError}</p>}
      <div className="coach-start"><span><ListChecks size={16} /> 交卷后查看五维评分</span>
        <button className="primary" disabled={!plan || plan.selected.length < count || creating}>{creating ? "正在组卷…" : "开始训练"}<ArrowRight /></button></div>
    </section>
  </form>;
}
