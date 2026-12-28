import { useEffect, useRef, useState, type ChangeEvent, type FormEvent } from "react";
import { Database, RefreshCw } from "lucide-react";
import { api } from "./api";
import { explain, Pager, pageSize, type Catalog } from "./CoachPlan";

type ProductItem = { product_id: string; active: number; sample: boolean; mode: Catalog["mode"] };
type Products = { items: ProductItem[]; total: number; production: boolean };
type ProductProps = {
  current: string; manager: boolean; disabled: boolean; revision: number;
  select: (code: string) => void; refreshSources: () => void; ready: (isReady: boolean) => void;
};

/**
 * 在登录店铺的实际目录中选择商品，运营还可录入新编号。
 * @param props ProductProps 当前编号、管理权限、忙碌状态、刷新序号及选择和就绪回调。
 * @returns 商品选择与翻页元素。
 * @throws 无，目录读取失败时可独立重试。
 */
export function ProductPicker({ current, manager, disabled, revision, select, refreshSources, ready }: ProductProps) {
  const [data, setData] = useState<Products>();
  const [error, setError] = useState("");
  const [offset, setOffset] = useState(0);
  const [retry, setRetry] = useState(0);
  const [loading, setLoading] = useState(false);
  const [code, setCode] = useState("");
  const initial = useRef(!current);

  /** 仅首次进入时自动选择本店可用商品。无参数，返回取消函数，无异常。 */
  function load() {
    const controller = new AbortController();
    /** 请求单页目录。无参数，返回 Promise<void>，失败留在选择区。 */
    async function read() {
      setError("");
      setLoading(true);
      try {
        const result = await api<Products>("/api/products?limit=" + pageSize + "&offset=" + offset, { signal: controller.signal });
        if (controller.signal.aborted) return;
        setData(result);
        if (initial.current) {
          initial.current = false;
          // 未审核商品留在管理目录，禁止把无可用题源的条目当成正常训练题库。
          let active = "";
          for (const item of result.items) {
            if (item.active > 0 && !(result.production && item.sample)) {
              active = item.product_id;
              break;
            }
          }
          if (active) select(active);
        }
        ready(true);
      } catch (reason) {
        if (!controller.signal.aborted) {
          setError(explain(reason));
          ready(true);
        }
      } finally {
        if (!controller.signal.aborted) setLoading(false);
      }
    }
    void read();
    /** 目录切换后忽略迟到响应。无参数、返回值或异常。 */
    return function cancel() { controller.abort(); };
  }
  useEffect(load, [offset, retry, revision]);

  /** 根据选择框事件 event 切换商品，返回空，无异常。 */
  function choose(event: ChangeEvent<HTMLSelectElement>) {
    setCode("");
    select(event.target.value);
  }
  /** 修改待添加编号。参数 event 为输入事件，无返回值或异常。 */
  function edit(event: ChangeEvent<HTMLInputElement>) { setCode(event.target.value); }
  /** 应用手输编号，禁止带店铺或其他附加字段。参数 event 为表单事件，返回空，无异常。 */
  function apply(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!code.trim() || disabled || loading) return;
    initial.current = false;
    select(code.trim());
    setCode("");
  }
  /** 重新加载商品列表。无参数、返回值或异常。 */
  function refresh() {
    setRetry(retry + 1);
    if (current) refreshSources();
  }

  const items = [];
  let includesCurrent = false;
  for (const item of data?.items ?? []) {
    if (data?.production && item.sample) continue;
    if (item.product_id === current) includesCurrent = true;
    items.push(<option value={item.product_id} key={item.product_id}>
      {item.product_id} · {item.sample ? "演示" : item.mode === "local" ? "本地" : "已同步"} · {item.active} 条可用
    </option>);
  }
  return <section className="coach-catalog panel">
    <div className="between">
      <div className="actions">
        <strong>当前商品</strong>
        <select aria-label="本店商品" value={current} onChange={choose} disabled={loading || disabled || !items.length}>
          {!includesCurrent && <option disabled value={current}>{current || (loading ? "读取中…" : "请选择商品")}</option>}
          {items}
        </select>
        <button className="icon-btn" aria-label="刷新商品列表" disabled={loading || disabled} onClick={refresh}><RefreshCw /></button>
      </div>
      {manager && <form className="actions coach-product" onSubmit={apply}>
        <input name="product" aria-label="商品编号" required maxLength={100} value={code} onChange={edit} placeholder="输入其他商品编号" disabled={disabled || loading} />
        <button disabled={disabled || loading || !code.trim() || code.trim() === current}>切换商品</button>
      </form>}
    </div>
    {error && <p role="alert" className="notice danger">{error}</p>}
    {!!data && <Pager offset={offset} total={data.total} load={setOffset} busy={loading || disabled} />}
  </section>;
}

type IndexStatus = {
  product_id: string; mode: "lexical" | "semantic"; model: string | null; dimensions: number | null;
  total: number; indexed: number; pending: number; sample: boolean;
};
type IndexProps = { productId: string; catalog: Catalog; disabled: boolean; lock: (busy: boolean) => void };

/** 展示向量索引进度，仅在用户确认时构建单批向量。参数 props 为 IndexProps，返回管理区，无外抛异常。 */
export function IndexPanel({ productId, catalog, disabled, lock }: IndexProps) {
  const [index, setIndex] = useState<IndexStatus>();
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [revision, setRevision] = useState(0);
  const [loading, setLoading] = useState(false);
  const serial = useRef(0);
  const path = "/api/sources/index";
  const query = path + "?product_id=" + encodeURIComponent(productId);

  /** 仅接受最后一次读取的进度。无参数，返回 Promise<void>，失败显示重试。 */
  async function read() {
    const id = ++serial.current;
    setLoading(true);
    setError("");
    try {
      const result = await api<IndexStatus>(query);
      if (result.product_id !== productId || result.mode !== catalog.retrieval_mode || result.sample !== catalog.sample) throw new Error("索引和当前商品目录不一致，请刷新商品列表。");
      if (id === serial.current) setIndex(result);
    } catch (reason) {
      if (id === serial.current) {
        setIndex(undefined);
        setError(explain(reason));
      }
    } finally {
      if (id === serial.current) setLoading(false);
    }
  }

  /** 商品或审核状态改变后读取最新索引。无参数，返回清理函数，无异常。 */
  function monitor() {
    void read();
    /** 注销旧请求。无参数、返回值或异常。 */
    return function cancel() { serial.current++; };
  }
  useEffect(monitor, [catalog, revision, productId]);

  /** 手工核对进度。无参数、返回值或异常。 */
  function refresh() { setRevision(revision + 1); }

  /** 仅构建缺失向量，成功后独立回读。参数 event 为批次表单事件，返回 Promise<void>，失败不自动重试。 */
  async function build(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (disabled || loading || index?.mode !== "semantic" || !index.pending || (catalog.production && index.sample)) return;
    const limit = Number(new FormData(event.currentTarget).get("limit"));
    lock(true);
    setError("");
    setNotice("");
    try {
      const result = await api<IndexStatus & { processed: number }>(path, {
        method: "POST", body: JSON.stringify({ product_id: productId, limit }),
      });
      setNotice("本批已处理 " + result.processed + " 条。");
      await read();
    } catch (reason) {
      setError(explain(reason));
    } finally {
      lock(false);
    }
  }
  return <section className="panel stack coach-index">
    <div className="panel-head"><h2><Database />检索索引</h2><button className="small" onClick={refresh} disabled={disabled || loading}><RefreshCw />刷新索引</button></div>
    {error && <p className="notice danger" role="alert">{error}</p>}
    {notice && <p role="status">{notice}</p>}
    {index?.mode === "semantic" ? <>
      <div className="between"><strong>{index.model} · {index.dimensions} 维</strong><span>已索引 {index.indexed} / {index.total} · 待处理 {index.pending}</span></div>
      <div className="progress"><i style={{ width: (index.total ? index.indexed / index.total * 100 : 0) + "%" }} /></div>
      <form className="actions" onSubmit={build}><label>本批上限 <input name="limit" type="number" min={1} max={128} defaultValue={32} required /></label>
        <button className="primary" disabled={disabled || loading || !index.pending || (catalog.production && index.sample)}>构建一批向量</button>
        <small>按模型服务配置执行，可能产生费用。</small>
      </form>
    </> : index && <p className="muted">当前使用词面检索，无需构建向量。</p>}
  </section>;
}
