import { useEffect, useRef, useState, type ChangeEvent, type FormEvent } from "react";
import { ClipboardCheck, FilePlus2, RefreshCw, Send } from "lucide-react";
import { api, type User } from "./api";
import { explain, Pager, pageSize, time } from "./CoachPlan";

const states = { pending: "待审核", approved: "已通过", rejected: "已驳回" };
type Submission = {
  id: string; version: number; status: keyof typeof states; source: string; kind: "article" | "chunk";
  author: string; author_id: string; scene: string; confidence: number; created_at: string;
  question: string; body: string; reason: string | null; reviewer: string | null;
  reviewed_at: string | null; source_id: string | null;
};
type Props = {
  productId: string; production: boolean; user: User; reload: (offset: number) => Promise<void>;
  disabled: boolean; onBusy: (busy: boolean) => void;
};

/** 以商品和角色为边界管理本地材料。参数 props 为 Props，返回送审与审核界面，网络异常在页面展示。 */
export default function LocalSources({ productId, production, user, reload, disabled, onBusy }: Props) {
  const [records, setRecords] = useState<{ items: Submission[]; total: number }>();
  const [status, setStatus] = useState("pending");
  const [offset, setOffset] = useState(0);
  const [revision, setRevision] = useState(0);
  const [editing, setEditing] = useState(false);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const [readError, setReadError] = useState("");
  const retry = useRef({ payload: "", id: "" });
  const submitting = useRef(false);

  /** 读取当前商品的送审页，无参数，返回取消旧请求的清理函数；读取异常在审核列表显示。 */
  function load() {
    const controller = new AbortController();
    setRecords(undefined);
    setReadError("");
    const query = new URLSearchParams({ product_id: productId, offset: String(offset), limit: String(pageSize) });
    if (status) query.set("status", status);
    /** 执行受取消信号控制的分页查询。无参数，异步返回空值，接口异常在列表显示。 */
    async function read() {
      try {
        const rows = await api<{ items: Submission[]; total: number }>("/api/sources/local?" + query, { signal: controller.signal });
        if (!controller.signal.aborted) setRecords(rows);
      } catch (reason) {
        if (!controller.signal.aborted) setReadError(explain(reason));
      }
    }
    void read();
    /** 离开本页后停止接收旧结果。无参数和返回值，无异常。 */
    return function cancel() { controller.abort(); };
  }
  useEffect(load, [productId, offset, status, revision]);

  /** 触发当前页刷新，无参数和返回值，无异常。 */
  function refresh() { setRevision(revision + 1); }
  /** 打开或关闭新建表单，无参数和返回值，无异常。 */
  function toggle() {
    setEditing(!editing);
    setNotice("");
    setError("");
  }
  /** 根据状态筛选事件 event 回到第一页，返回空值，无异常。 */
  function filter(event: ChangeEvent<HTMLSelectElement>) {
    setStatus(event.target.value);
    setOffset(0);
    setNotice("");
    setError("");
  }
  /** 同步写入互斥标记 value（布尔值）和外层目录状态，返回空值，无异常。 */
  function lock(value: boolean) {
    submitting.current = value;
    onBusy(value);
  }
  /** 将新建表单事件 event 转换为不可变材料，异步返回空值，失败保留原输入供修改或幂等重试。 */
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (submitting.current || disabled) return;
    const data = new FormData(event.currentTarget);
    const material = {
      product_id: productId, source: data.get("source"), kind: data.get("kind"), scene: data.get("scene"),
      question: data.get("question"), body: data.get("body"), confidence: Number(data.get("confidence")) / 100,
    };
    const payload = JSON.stringify(material);
    // 保留提交标识，网络中断后相同内容的手动重试不会生成两条送审记录。
    if (retry.current.payload !== payload) {
      retry.current = { payload, id: Array.from(crypto.getRandomValues(new Uint32Array(4))).join("-") };
    }
    lock(true);
    setNotice("");
    setError("");
    try {
      const row = await api<Submission>("/api/sources/local", {
        method: "POST", body: JSON.stringify({ ...material, request_id: retry.current.id }),
      });
      retry.current = { payload: "", id: "" };
      setEditing(false);
      setOffset(0);
      setStatus(row.status);
      setNotice("已提交「" + row.source + "」 · " + states[row.status]);
      refresh();
      await reload(0);
    } catch (reason) {
      setError(explain(reason));
    } finally {
      lock(false);
    }
  }
  /** 依据审核表单事件 event 与记录 row（Submission）提交一次版本化决定，异步返回空值，冲突或网络错误在页内展示。 */
  async function review(event: FormEvent<HTMLFormElement>, row: Submission) {
    event.preventDefault();
    if (submitting.current || disabled) return;
    const data = new FormData(event.currentTarget);
    const approved = data.get("decision") === "approved";
    lock(true);
    setNotice("");
    setError("");
    try {
      await api<Submission>("/api/sources/local/" + row.id + "/review", {
        method: "POST", body: JSON.stringify({ approved, version: row.version, reason: data.get("reason") }),
      });
      setNotice("「" + row.source + "」" + (approved ? "已通过并加入题源目录。" : "已驳回。"));
      setOffset(0);
      refresh();
      if (approved) await reload(0);
    } catch (reason) {
      setError(explain(reason));
    } finally {
      lock(false);
    }
  }

  const entries = [];
  for (const row of records?.items ?? []) {
    // 生产审核需要第二位操作者，只有明确的非生产管理员可以自审合成材料。
    const canReview = (user.role === "admin" || user.role === "reviewer") &&
      (row.author_id !== user.user_id || (user.role === "admin" && production === false));
    /** 绑定当前不可变快照。参数 event 为表单事件，无返回值，审核异常由 review 处理。 */
    function decide(event: FormEvent<HTMLFormElement>) { void review(event, row); }
    entries.push(<details className="coach-material" key={row.id}>
      <summary><strong>{row.source}</strong> · {row.scene} · {states[row.status]} <small>{row.author} · {time(row.created_at)}</small></summary>
      <div className="stack inset">
        <small>{row.kind === "article" ? "文章" : "片段"} · 置信度 {Math.round(row.confidence * 100)}%</small>
        <div><strong>客户问题</strong><p>{row.question}</p></div>
        <div><strong>参考回答</strong><p>{row.body}</p></div>
        {row.reviewed_at && <div><strong>{row.reviewer} · {time(row.reviewed_at)}</strong><p>{row.reason}</p>
          {row.source_id && <small>已发布题源 · {row.source_id}</small>}</div>}
        {row.status === "pending" && !canReview && <small>等待另一位主管或管理员审核。</small>}
        {row.status === "pending" && canReview && <form className="stack" onSubmit={decide}>
          <label className="field">审核意见<textarea name="reason" required maxLength={500} rows={2} disabled={disabled} /></label>
          <div className="actions"><select aria-label="审核结论" name="decision" required defaultValue="" disabled={disabled}>
            <option value="" disabled>选择结论</option><option value="approved">通过并发布</option><option value="rejected">驳回</option>
          </select><button className="primary" disabled={disabled}><ClipboardCheck />提交审核结论</button></div>
        </form>}
      </div>
    </details>);
  }
  return <section className="panel stack coach-local">
    <div className="panel-head"><div><h2><ClipboardCheck />本地题源审核</h2><small>{productId} · {user.role === "operator" ? "我的送审记录" : "本店送审记录"}</small></div>
      <div className="actions"><select aria-label="审核状态" value={status} onChange={filter} disabled={disabled}>
        <option value="">全部记录</option><option value="pending">待审核</option><option value="approved">已通过</option><option value="rejected">已驳回</option>
      </select><button onClick={refresh} disabled={disabled} aria-label="刷新审核记录"><RefreshCw /></button>
        <button className="primary" disabled={disabled} onClick={toggle}><FilePlus2 />{editing ? "取消新建" : "新建题源"}</button></div>
    </div>
    {error && <p className="notice danger" role="alert">{error}</p>}
    {notice && <p className="notice success" role="status">{notice}</p>}
    {editing && <form className="stack inset" onSubmit={submit}><fieldset disabled={disabled} className="stack coach-settings">
      <div className="coach-pair">
        <label className="field">来源名称<input name="source" required maxLength={200} placeholder="资料名称和版本" /></label>
        <label className="field">销售场景<input name="scene" required maxLength={100} placeholder="例如商品介绍" /></label>
        <label className="field">材料类型<select name="kind"><option value="article">文章</option><option value="chunk">片段</option></select></label>
        <label className="field">置信度（%）<input name="confidence" type="number" required min={0} max={100} defaultValue={90} /></label>
      </div>
      <label className="field">客户问题<textarea required rows={2} name="question" maxLength={1000} /></label>
      <label className="field">参考回答<textarea required rows={3} name="body" maxLength={5000} /></label>
      <div className="actions"><button className="primary"><Send />提交审核</button></div>
    </fieldset></form>}
    {readError ? <p className="notice danger" role="alert">{readError}</p> : !records ? <p role="status">正在读取送审记录…</p> :
      entries.length > 0 ? entries : <small>当前筛选下没有送审记录。</small>}
    {records && <Pager offset={offset} total={records.total} busy={disabled} load={setOffset} />}
  </section>;
}
