import { taskTitle } from "@/features/skills/dashboard/RunningTasks";

export const levels = {
  info: "信息",
  warning: "警告",
  error: "错误",
} as const;
const events: Record<string, string> = {
  "worker.task_started": "开始执行",
  "worker.task_transition": "Worker 更新任务状态",
  "worker.task_handler_error": "Worker 执行异常",
  "worker.task_result_write_failed": "任务状态写入失败",
  "worker.task_lease_lost": "Worker 不再持有任务租约",
  "worker.task_heartbeat_failed": "Worker 无法确认任务租约",
  "skill.evolution_partial": "部分进化分组未完成",
  "skill.group_failed": "进化分组未完成",
  "model.output_invalid": "模型输出未通过校验",
  "model.request_failed": "模型请求未完成",
  "ma.request_failed": "MA 请求异常",
  "replay.evidence_unavailable": "回放证据不可用",
};
const values: Record<string, string> = {
  empty_response: "模型返回为空",
  rate_limited: "上游返回 HTTP 429（限流）",
  upstream_http_error: "上游返回 HTTP 错误",
  model_queue_full: "本地模型队列已满，未发起模型请求",
  model_request_exceeds_tpm: "单次请求的估算 Token 超过本地 TPM 预算",
  replay_capacity_unavailable: "等待回放容量，已让出 Worker 执行位置",
  model_queue_timeout: "本地模型队列等待超时，未发起模型请求",
  model_config_missing: "Judge 模型或端点未配置",
  model_transport_timeout: "模型请求未及时收到响应，尚不能判断是网络还是上游缓慢",
  model_transport_failed: "未收到模型服务的 HTTP 错误响应，请检查网络或网关",
  model_request_timeout: "请求超时，尚无法确定耗时发生在本地还是上游",
  invalid_model_object: "模型未返回 JSON 对象",
  judge_scheduler_unavailable: "本地 Judge 调度不可用",
  judge_unavailable: "Judge 暂不可用，原因待确认",
  invalid_checklist_output: "Judge 返回的 Checklist 结构不合规",
  invalid_trace_selection: "模型返回的证据引用无法核对",
  invalid_judge_input: "Judge 输入的 Checklist 不合规",
  judge_input_preparation_failed: "Judge 证据准备失败",
  judge_input_too_large: "Judge 证据超过本地处理上限",
  media_evidence_unavailable: "成片媒体证据无法提交给 Judge",
  ma_connection_busy: "等待同一 MA 连接上的其他任务（未发起 MA 请求）",
  ma_collection_yielded: "采集进度已保存，让出连接后自动续跑",
  ma_transport_failed: "MA 请求连接异常，未确认云端响应",
  output_truncated: "模型输出达到长度上限",
  invalid_json: "JSON 无法解析",
  missing_array: "缺少预期数组字段",
  invalid_array_type: "预期字段不是数组",
  invalid_array_item: "数组包含非对象元素",
  retries_exhausted: "已用尽重试次数",
  handler_failed: "任务处理失败",
  ma_replay_waiting: "等待 MA 回放返回",
  ma_research_pending: "等待 MA 研究任务推进",
  ma_research_paging: "等待继续读取研究结果",
  ma_research_next_stage: "等待进入下一研究阶段",
  ma_research_stop: "等待确认研究任务停止",
  research_setup_pending: "等待研究环境就绪",
  research_setup_busy: "研究环境正在准备中",
  evolution_busy: "正在等待进化执行位置",
  candidate_source_dataset_pending: "等待候选来源数据集就绪",
  ModelAdmissionTimeout: "模型请求在本地调度时超时",
  ModelRequestExceedsTPM: "单次模型请求超出本地 TPM 预算",
  experience_incomplete: "部分经验分组尚未完成",
  topic_merge_deferred: "经验主题归并已推迟",
  EvidenceStageTimeout: "提取证据超时",
  MethodologyOutputError: "方法提取结果未通过校验",
  PlanningDeferred: "候选规划已推迟",
  LLMOverloadedError: "本地模型调度繁忙",
  TimeoutError: "执行超时，具体环节待确认",
  retry: "请求重试",
  wait_external: "等待外部结果",
  reconcile: "核对任务结果",
  succeed: "本次执行结束",
  fail: "执行失败",
  succeeded: "执行完成",
  failed: "失败",
  partial: "部分完成",
  retry_wait: "等待重试",
  defer: "自动延期，不消耗执行重试次数",
  waiting_external: "等待外部结果",
  reconciling: "正在对账",
  cancelled: "已取消",
  __no_skill__: "未关联 Skill 的会话组",
  evidence_extraction: "证据提取",
  "replay.judge.checklist": "回放 Checklist 判定",
  "replay.judge.media": "回放成片判定",
  candidate_planning: "候选规划",
  CandidateChangedDuringPlanning: "规划期间候选已更新，只重试这一组",
  dataset_requires_self_contained_text_session: "来源会话未通过数据集合成准入",
  dataset_material_arrived_after_task: "素材在任务开始后才出现，当前回放不能按原顺序挂载",
  dataset_original_attachments_unavailable: "原始附件无法取得或校验，请检查来源文件",
  dataset_requires_three_real_delivery_rounds: "来源会话未达到三轮真实交付",
  dataset_original_checklist_invalid: "原会话验收清单无法核对",
  dataset_final_delivery_synthesis_unavailable: "最终交付清单暂未合成",
  dataset_delivery_evidence_unavailable: "暂无法核对交付轮次",
  dataset_synthesis_source_unavailable: "找不到与候选绑定的原始会话",
};
export function displayValue(value: string | number | undefined) {
  return typeof value === "string" && Object.prototype.hasOwnProperty.call(values, value) ? values[value] : value;
}
export const fields: Record<string, string> = {
  stage: "阶段", reason: "原因", validation_error: "校验结论", expected_key: "预期字段",
  batch_id: "批次 ID", batch_size: "批次轮次数", format_attempt: "格式校验次数",
  model: "模型", finish_reason: "停止原因", response_id: "模型响应 ID", request_id: "模型请求 ID",
  input_tokens: "输入 Token", output_tokens: "输出 Token", max_output_tokens: "输出 Token 上限",
  output_chars: "输出字符数", parse_position: "JSON 失败位置", http_status: "HTTP 状态码",
  status: "状态", error_code: "错误码", error_type: "异常类型", retry_task_id: "重试任务 ID",
  failure_origin: "来源分类", ready_to_claim_ms: "就绪至领取（毫秒）", attempt_elapsed_ms: "本次耗时（毫秒）",
  group_count: "分组数", failed_group_count: "失败分组数", skill_group: "Skill 分组", session_count: "涉及会话",
};
const origins: Record<string, string> = {
  local_wait: "工程 · 本地等待",
  engineering: "工程",
  model_output: "模型输出",
  model_service: "模型服务",
  ma_service: "MA 服务",
  artifact_service: "文件服务",
  evidence: "回放证据",
  transport: "网络 / 网关",
  unknown: "来源待确认",
};

export type LogLevel = keyof typeof levels;
export type Entry = {
  id: string; occurred_at: string; task_id: string; task_kind: string; attempt: number;
  level: LogLevel; event: string; details: Record<string, string | number>;
};

function originFor({ event, details }: Entry) {
  if (details.error_code === "ma_connection_busy" || details.error_code === "ma_collection_yielded") {
    return origins.local_wait;
  }
  const explicit = typeof details.failure_origin === "string" && Object.prototype.hasOwnProperty.call(origins, details.failure_origin)
    ? origins[details.failure_origin] : undefined;
  if (explicit) return explicit;
  if (event === "replay.evidence_unavailable") return origins.evidence;
  if (event === "model.output_invalid") return origins.model_output;
  if (event === "model.request_failed") {
    if (["LLMOverloadedError", "ModelAdmissionTimeout", "ModelRequestExceedsTPM"].includes(String(details.error_type))) {
      return origins.engineering;
    }
    return typeof details.http_status === "number" ? origins.model_service : origins.unknown;
  }
  if (["worker.task_result_write_failed", "worker.task_lease_lost", "worker.task_heartbeat_failed"].includes(event)) {
    return origins.engineering;
  }
  if (event === "ma.request_failed" || event === "worker.task_handler_error" || details.status === "failed") return origins.unknown;
  return undefined;
}

const tasks: Record<string, string> = {
  "session.pull": "拉取会话", "session.normalize": "整理会话", "session.split": "拆分会话",
  "session.analyze": "分析会话", "session.archive": "归档会话",
  "skill.daily_report": "进化日报", "skill.transfer": "Skill 迁移",
  "memory.aggregate": "记忆聚合", "memory.compile": "记忆编译", "memory.replay": "记忆回放",
  "miner.track_compile": "跟踪知识编译", "miner.rebuild_index": "重建索引",
  "miner.skill_operation": "技能挖掘", "miner.skill_compile": "编译挖掘结果",
  "ma.discover": "发现 MA 资源", "ma.collect": "采集 MA 会话", "ma.reconcile": "同步 MA 资源",
  "ma.prompt": "MA 提示词", "ma.prompt_publish": "发布 MA 提示词",
  "ma.delete": "删除 MA 连接",
};

// A log describes one event in one attempt. An error can be followed by a successful retry,
// and a Worker completion can follow a partial result. Neither is a business verdict.
function eventTitle(row: Entry) {
  const { event, details: d } = row;
  if (event === "worker.task_transition") {
    if (d.status === "failed") return "任务未完成";
    if (d.reason === "defer") return "任务延期";
    if (d.status === "succeeded") return "本次执行结束";
    if (typeof d.status === "string" && values[d.status]) return values[d.status];
  }
  if (d.failure_origin === "artifact_service") return "文件下载请求异常";
  if (event === "skill.group_failed" && typeof d.stage === "string" && values[d.stage]) {
    return values[d.stage] + "未完成";
  }
  return events[event] || "任务事件";
}

function duration(ms: number) {
  return ms < 1000 ? Math.round(ms) + " 毫秒" : (ms / 1000).toFixed(1) + " 秒";
}

function explanation({ event, details: d }: Entry) {
  if (event === "skill.evolution_partial" && typeof d.failed_group_count === "number" && d.group_count) {
    return `${d.group_count} 组中有 ${d.failed_group_count} 组未完成`;
  }
  if (d.http_status === 429) return values.rate_limited;
  if (typeof d.http_status === "number") return `上游返回 HTTP ${d.http_status}`;
  const code = (d.failure_origin && d.reason) || d.error_code
    || (event !== "worker.task_transition" && d.reason) || d.error_type;
  if (typeof code === "string") {
    if (code.startsWith("handler_exception:")) return "任务处理时发生异常";
    if (Object.prototype.hasOwnProperty.call(values, code)) return values[code];
    if (d.reason !== "defer") return "展开查看详细记录";
  }
  if (event === "worker.task_started" && typeof d.ready_to_claim_ms === "number") {
    return "领取前等待 " + duration(d.ready_to_claim_ms);
  }
  if (d.reason === "defer" && d.status !== "failed") return values.defer;
  if (typeof d.attempt_elapsed_ms === "number") return "本次耗时 " + duration(d.attempt_elapsed_ms);
  return "";
}

function guidance({ event, details: d, level }: Entry) {
  if (d.retry_task_id) return "查看重试任务，确认未完成的分组是否已补跑。";
  if (d.status !== "failed" && (d.reason === "defer" || d.error_code === "ma_connection_busy"
    || d.error_code === "ma_collection_yielded")) return "等待调度自动续跑。若长期没有进展，查看同一任务的后续记录。";
  if (d.http_status === 429) return "先查看同一任务是否已重试。若反复限流，核对服务配额和并发量。";
  if (d.http_status === 401 || d.http_status === 403) return "核对所用连接的身份和目标资源访问权限。";
  if (d.reason === "output_truncated") return "对照输出 Token 和输出上限，检查是否需要缩小单批输入。";
  if (event === "model.output_invalid") return "核对预期字段与校验结论，再查看下一次格式校验是否通过。";
  if (event === "replay.evidence_unavailable") return "核对回放所需的原始附件和产物是否仍可读取。";
  if (d.failure_origin === "artifact_service") return "检查文件是否仍可下载，并核对文件访问权限。";
  if (d.failure_origin === "transport") return "核对请求时间及网关记录，确认服务端是否已收到请求。";
  if (d.reason === "model_queue_full" || d.reason === "model_queue_timeout"
    || d.error_type === "LLMOverloadedError" || d.error_type === "ModelAdmissionTimeout") {
    return "查看本地模型队列和并发设置，确认等待中的请求是否持续积压。";
  }
  if (event === "worker.task_lease_lost" || event === "worker.task_heartbeat_failed") {
    return "先检查是否已有其他 Worker 接手，再核对原 Worker 的心跳记录。";
  }
  if (event === "skill.group_failed") return "按同一任务查找对应阶段的异常，确认该分组是否已重试。";
  if (d.status === "failed") return "查看同一任务在失败前的记录，定位最早出现的异常。";
  if (level !== "info") return "查看同一任务的前后记录，确认是否出现重试或后续结果。";
}

export function presentLog(row: Entry) {
  const origin = originFor(row);
  const d = row.details;
  const wait = origin === origins.local_wait || (row.event === "worker.task_transition" && d.reason === "defer");
  const level = wait && d.status !== "failed" && row.level === "warning" ? "info" : row.level;
  return {
    level, origin, task: tasks[row.task_kind] || taskTitle({ job_id: row.task_id, kind: row.task_kind }),
    title: eventTitle(row), summary: explanation(row), advice: guidance(row),
  };
}
