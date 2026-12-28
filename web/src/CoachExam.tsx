import { useEffect, useState, type ChangeEvent, type FormEvent, type MouseEvent } from "react";
import { ArrowLeft, BadgeCheck, BookOpenCheck, Check, ChevronLeft, ChevronRight, ClipboardCheck, History, MessageCircle, PencilLine, RefreshCw, Save, Send, ShieldCheck } from "lucide-react";
import { api } from "./api";
import { Origin, PlanView, RouteReceipt, difficultyNames, explain, time, type Plan, type Receipt, type Source } from "./CoachPlan";

export type Summary = {
  id: string; goal: string; difficulty: keyof typeof difficultyNames; status: "draft" | "submitted" | "graded" | "reviewed";
  version: number; student: string; student_id: string; question_count: number; created_at: string;
  submitted_at: string | null; score: number | null; original_score: number | null;
};
type Question = { id: string; prompt: string; source: Source; answer: string; reference?: string; evidence?: string };
type RecordBase = { id: string; operator: string; operator_id: string; version: number; created_at: string };
type Grade = RecordBase & {
  score: number; dimensions: Record<string, number>; reasons: Record<string, string>; model: string; temperature: number;
  provenance?: Receipt;
};
type Review = RecordBase & { old_score: number; new_score: number; reason: string };
export type Exam = Summary & {
  plan: Plan; questions: Question[]; grades: Grade[]; reviews: Review[]; model_mode: string; model: string; generation_temperature: number;
  volatility: { count: number; min: number | null; max: number | null; mean: number | null; stddev: number | null };
};
type Action = "answers" | "submit" | "grade" | "review" | "refresh";
type ExamProps = {
  initial: Exam; warning: string; supervisor: boolean; onBack: () => void;
  onDirty: (changed: boolean) => void; onBusy: (working: boolean) => void;
};
const statuses = { draft: "作答中", submitted: "待评分", graded: "已评分", reviewed: "已复核" };
const colors = { draft: "neutral", submitted: "warning", graded: "info", reviewed: "success" };
const dimensions = ["实战性", "需求把握", "销售策略", "话术自然度", "红线检查"];

/** 从持久化答卷提取编辑初值。参数 exam 为 Exam，返回按题号索引的文本字典，无异常。 */
function savedAnswers(exam: Exam) {
  const answers: Record<string, string> = {};
  for (const question of exam.questions) answers[question.id] = question.answer;
  return answers;
}

/** 显示答卷状态。参数 status 为 Summary 状态，返回徽标元素，无异常。 */
export function ExamStatus({ status }: Pick<Summary, "status">) {
  return <span className={"badge " + colors[status]}>{statuses[status]}</span>;
}

/**
 * 按题切换草稿或交卷后的只读对照，所有写入使用本次读到的答卷版本。
 * @param props ExamProps 包含初始快照、角色和父级导航状态回调。
 * @returns 答卷页面 React 元素。
 * @throws 无，失败后保留未提交内容及重试入口。
 */
export default function CoachExam({ initial, warning, supervisor, onBack, onDirty, onBusy }: ExamProps) {
  const [exam, setExam] = useState(initial);
  const [answers, setAnswers] = useState(savedAnswers(initial));
  const [index, setIndex] = useState(0);
  const [error, setError] = useState(warning);
  const [info, setInfo] = useState("");
  const [busy, setBusy] = useState("");
  const [confirm, setConfirm] = useState<"submit" | "refresh" | "">("");
  const draft = exam.status === "draft";
  const question = exam.questions[index];
  const count = exam.questions.length;
  const path = "/api/exams/" + exam.id;
  const nav = [];
  let completed = 0;
  let dirty = false;

  /** 选择题号。参数 event 为按钮事件，返回空，无异常。 */
  function go(event: MouseEvent<HTMLButtonElement>) {
    setIndex(Number(event.currentTarget.value));
    setConfirm("");
    document.getElementById("coach-question")?.scrollIntoView({ block: "start" });
  }

  for (const [i, item] of exam.questions.entries()) {
    const filled = !!answers[item.id].trim();
    if (filled) completed++;
    if (draft && answers[item.id] !== item.answer) dirty = true;
    nav.push(<button key={item.id} className={i === index ? "current" : filled ? "filled" : ""}
      aria-current={i === index ? "step" : undefined} aria-label={`第 ${i + 1} 题，${filled ? "已作答" : "未作答"}`}
      value={i} onClick={go}>{i + 1}{filled && <Check size={12} />}</button>);
  }

  /** 导航前保护未保存答案。无参数，返回清理函数或空值，无异常。 */
  function protect() {
    onDirty(dirty);
    if (!dirty) return;
    /** 关闭浏览器前请求确认。参数 event 为页面卸载事件，无返回值或异常。 */
    function guard(event: BeforeUnloadEvent) {
      event.preventDefault();
      event.returnValue = true;
    }
    window.addEventListener("beforeunload", guard);
    /** 移除监听。无参数、返回值或异常。 */
    return function release() { window.removeEventListener("beforeunload", guard); };
  }
  useEffect(protect, [dirty, onDirty]);

  /** 编辑单题答案。参数 event 为文本域修改事件，无返回值或异常。 */
  function change(event: ChangeEvent<HTMLTextAreaElement>) {
    setAnswers({ ...answers, [question.id]: event.currentTarget.value });
    setInfo("");
    setConfirm("");
  }

  /**
   * 操作答卷。交卷与首次评分是两次独立写入，禁止评分失败时再交卷。
   * @param action Action 读写动作。
   * @param review 可选复核对象，包含数值总分和字符串理由。
   * @returns Promise<void>，仅在写成功后替换编辑状态。
   * @throws 无，版本冲突需要显式刷新。
   */
  async function perform(action: Action, review?: { score: number; reason: string }) {
    if (busy) return;
    setConfirm("");
    setError("");
    setInfo("");
    setBusy(action === "grade" ? "正在评分…" : action === "refresh" ? "正在刷新…" : "正在保存…");
    onBusy(true);
    let saved: Exam | undefined;
    let grading = false;
    try {
      if (action !== "refresh") {
        const payload = action === "review" ? review : action === "grade" ? {} : { answers };
        saved = await api<Exam>(path + "/" + action, {
          method: action === "answers" ? "PUT" : "POST", body: JSON.stringify({ version: exam.version, ...payload }),
        });
        setExam(saved);
        setAnswers(savedAnswers(saved));
        if (action === "submit") {
          grading = true;
          setBusy("已交卷，正在生成五维评分…");
          saved = await api<Exam>(path + "/grade", { method: "POST", body: JSON.stringify({ version: saved.version }) });
          grading = false;
          setExam(saved);
        }
      }
      const latest = await api<Exam>(path);
      setExam(latest);
      setAnswers(savedAnswers(latest));
      setInfo(({ answers: "草稿已保存", submit: "交卷成功，已完成评分", grade: "评分记录已更新", review: "复核已保存", refresh: "答卷已刷新" })[action]);
    } catch (reason) {
      const prefix = grading ? "已交卷，评分未确认。请刷新答卷后重试评分。 " : saved ? "已保存，回读失败，请刷新答卷。 " : "";
      setError(prefix + explain(reason));
    } finally {
      setBusy("");
      onBusy(false);
    }
  }

  /** 刷新前检查本地编辑。无参数、返回值或异常。 */
  function refresh() {
    if (dirty) setConfirm("refresh");
    else void perform("refresh");
  }
  /** 请求锁卷。无参数、返回值或异常。 */
  function requestSubmit() { setConfirm("submit"); }
  /** 恢复编辑。无参数、返回值或异常。 */
  function cancel() { setConfirm(""); }
  /** 执行明确选择的动作。无参数和返回值，接口异常由操作函数处理。 */
  function proceed() { if (confirm) void perform(confirm); }
  /** 保存草稿。无参数和返回值，接口异常由操作函数处理。 */
  function save() { void perform("answers"); }
  /** 首评或主管重评。无参数和返回值，接口异常由操作函数处理。 */
  function grade() { void perform("grade"); }
  /** 追加主管决定。参数 event 为表单提交事件，无返回值，接口异常由操作函数处理。 */
  function review(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    void perform("review", { score: Number(data.get("score")), reason: String(data.get("reason")).trim() });
  }

  return <>
    <div className="page-head">
      <div><h1>{draft ? "模拟实战" : "答卷复盘"}</h1>
        <p>{exam.student}　·　{difficultyNames[exam.difficulty]}　·　{count} 道开放题　·　{time(exam.submitted_at ?? exam.created_at)}</p></div>
      <div className="actions"><button onClick={onBack} disabled={!!busy}><ArrowLeft />返回列表</button>
        <button onClick={refresh} disabled={!!busy}><RefreshCw />刷新答卷</button></div>
    </div>
    {(busy || info) && <p className={"notice coach-feedback " + (busy ? "info" : "success")} role="status">{busy || info}</p>}
    {error && <p className="notice danger coach-feedback" role="alert">{error}</p>}
    {confirm === "refresh" && <div className="notice warning between" role="alert">
      刷新会覆盖未保存的答案。<div className="actions"><button onClick={cancel}>保留编辑</button><button onClick={proceed}>仍然刷新</button></div>
    </div>}
    <div className="coach-layout">
      <div className="stack">
        <section className="question stack" id="coach-question">
          <div className="between"><div className="actions"><span className="eyebrow">第 {index + 1} / {count} 题</span>
            <span className="tag">{question.source.scene}</span></div><ExamStatus status={exam.status} /></div>
          <div className="coach-dialogue">
            <span><MessageCircle size={20} /></span>
            <h2>{question.prompt}</h2>
          </div>
          {draft ? <label className="field"><span className="between">你的回答<small>{answers[question.id].length} / 2500</small></span>
            <textarea aria-label="你的回答" disabled={!!busy} maxLength={2500} value={answers[question.id]} onChange={change}
              placeholder="像回复客户一样，写下你的处理方式和建议…" /></label>
            : <div className="stack coach-answers">
              <div><h3><PencilLine size={16} /> 学员回答</h3><p>{question.answer}</p></div>
              <div><h3><BookOpenCheck size={16} /> 参考回答</h3><p>{question.reference}</p></div>
              {question.evidence && question.evidence !== question.reference && <details>
                <summary>审核原文</summary><p>{question.evidence}</p>
              </details>}
            </div>}
          <div className="between"><Origin source={question.source} />
            <div className="actions">
              <button disabled={!index} value={index - 1} onClick={go}><ChevronLeft />上一题</button>
              <button disabled={index === count - 1} value={index + 1} onClick={go}>下一题<ChevronRight /></button>
            </div>
          </div>
        </section>
        <details className="panel">
          <summary>组卷依据与题源</summary>
          <div className="stack"><strong>{exam.goal}</strong>
            <small>答卷 {exam.id} · V{exam.version}<br />出题模型 {exam.model} · 温度 {exam.generation_temperature}</small>
            <RouteReceipt data={exam.plan.generation} />
            <PlanView plan={exam.plan} /></div>
        </details>
        {!!exam.reviews.length && <Reviews items={exam.reviews} />}
      </div>
      <div className="stack">
        <section className="panel stack">
          <div className="panel-head"><h2><ClipboardCheck />{draft ? "作答进度" : "切换题目"}</h2><strong>{completed} / {count}</strong></div>
          {draft && <div className="progress"><i style={{ width: completed / count * 100 + "%" }} /></div>}
          <div className="coach-navigator">{nav}</div>
          {draft && <>
            <div className="between"><small>{dirty ? "有未保存的修改" : "与已存草稿一致"}</small>
              <button onClick={save} disabled={!!busy || !dirty}><Save />保存草稿</button></div>
            <button className="primary wide" onClick={requestSubmit} disabled={!!busy || completed !== count}><Send />交卷评分</button>
            {confirm === "submit" && <div className="notice warning stack" role="alert">交卷后无法修改回答。
              <div className="actions"><button onClick={cancel}>继续检查</button><button className="primary" onClick={proceed}>确认交卷</button></div>
            </div>}
          </>}
        </section>
        {draft && <section className="panel stack">
          <div className="panel-head"><h2><BadgeCheck />评分维度</h2></div>
          <div className="actions"><span className="tag">实战性</span><span className="tag">需求把握</span><span className="tag">销售策略</span>
            <span className="tag">话术自然度</span><span className="tag">红线检查</span></div>
          <small>每项满分 10 分，五项均分乘以 10 得到初始总分。</small>
        </section>}
        {exam.status === "submitted" && <section className="panel stack">
          <strong>答卷已锁定，等待评分</strong><button className="primary" disabled={!!busy} onClick={grade}>发起评分</button>
        </section>}
        {!!exam.grades.length && <ScoreCard exam={exam} key={exam.grades.length} />}
        {supervisor && !!exam.grades.length && <form className="panel stack" key={exam.reviews.length} onSubmit={review}>
          <div className="panel-head"><h2><ShieldCheck />主管复核</h2>
            <button type="button" className="small" disabled={!!busy} onClick={grade}><RefreshCw />重复评分</button></div>
          <small>重复评分用于检查波动，保留首评与已复核的成绩。</small>
          <label className="field">复核总分<input type="number" required min={0} max={100} step="any" name="score" defaultValue={exam.score ?? ""} disabled={!!busy} /></label>
          <label className="field">复核理由<textarea name="reason" disabled={!!busy} required maxLength={500} placeholder="说明校准依据和具体题号" /></label>
          <button className="primary" disabled={!!busy}>保存复核</button>
        </form>}
      </div>
    </div>
  </>;
}

/** 呈现每次模型评分与波动，隔离主管总分。参数 exam 为 Exam，返回成绩卡，无异常。 */
function ScoreCard({ exam }: { exam: Exam }) {
  const [round, setRound] = useState(exam.grades.length - 1);
  const grade = exam.grades[round];
  const stats = exam.volatility;
  const bars = [];
  const options = [];
  const reasons = [];
  let sum = 0;
  /** 切换机器评分批次。参数 event 为选择框事件，返回空，无异常。 */
  function choose(event: ChangeEvent<HTMLSelectElement>) { setRound(Number(event.target.value)); }
  for (const [i, item] of exam.grades.entries()) options.push(<option key={item.id} value={i}>{i === 0 ? "首评" : "第 " + (i + 1) + " 次"} · {item.score} 分</option>);
  for (const name of dimensions) {
    const points = grade.dimensions[name];
    sum += points;
    bars.push(<div className="bar-row" key={name}><span>{name}</span>
      <div className="progress"><i style={{ width: points * 10 + "%" }} /></div><b>{points}</b></div>);
    reasons.push(<div key={name}><strong>{name} · {points}</strong><p>{grade.reasons[name]}</p></div>);
  }
  return <section className="panel stack coach-score">
    <div className="between"><h2>当前成绩</h2><span className="badge info">首评 {exam.original_score} 分</span></div>
    <div className="score">{exam.score}<small> / 100</small></div>
    <div className="divider" />
    <label className="field">五维评分<select onChange={choose} value={round}>{options}</select></label>
    <div className="bars">{bars}</div>
    <small>五维均分 {Number((sum / 5).toFixed(3))} × 10 ≈ {grade.score} 分</small>
    <details><summary>查看评分依据</summary>
      <div className="stack coach-reasons">{reasons}<small>{grade.model} · 温度 {grade.temperature}<br />{grade.operator} · {time(grade.created_at)}</small>
        <RouteReceipt data={grade.provenance} /></div>
    </details>
    <div className="inset"><strong>评分波动 · 共 {stats.count} 次</strong>
      <p>范围 {stats.min} – {stats.max} 分</p><small>均分 {stats.mean}　总体标准差 {stats.stddev}</small></div>
  </section>;
}

/** 按实际提交顺序展示主管复核。参数 items 为 Review 数组，返回时间线元素，无异常。 */
function Reviews({ items }: { items: Review[] }) {
  const rows = [];
  for (const review of items) rows.push(<li className="success" key={review.id}>
    <strong>{review.old_score} → {review.new_score} 分 · {review.operator}</strong><time>{time(review.created_at)}</time>
    <p>{review.reason}</p><small>V{review.version} · {review.operator_id}</small>
  </li>);
  return <section className="panel"><div className="panel-head"><h2><History />复核历史</h2></div><ol className="timeline">{rows}</ol></section>;
}
