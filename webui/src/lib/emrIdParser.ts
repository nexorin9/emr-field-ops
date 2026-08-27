// 院内主键识别：纯前端确定性正则，无外部依赖。
// 与后端 emr_field_ops/id_parser.py 保持同构；规则变化须同步两边。

export type EmrIdType = 'case_id' | 'admission_id' | 'consent_id' | 'staff_id' | 'unknown'

export interface ParsedEmrId {
  type: EmrIdType
  id: string
  /** 是否符合该类型正则 */
  isValid: boolean
  /** 原始输入 */
  raw: string
}

// 规则：
//   case_id      ^DA\d{10,14}$    病案号
//   admission_id ^ZY\d{8,12}$     住院号
//   consent_id   ^SQ\d{6,12}$     同意书号
//   staff_id     ^D\d{4,8}$       工号
const PATTERNS: Array<{ type: EmrIdType; re: RegExp }> = [
  { type: 'case_id', re: /^DA\d{10,14}$/ },
  { type: 'admission_id', re: /^ZY\d{8,12}$/ },
  { type: 'consent_id', re: /^SQ\d{6,12}$/ },
  { type: 'staff_id', re: /^D\d{4,8}$/ },
]

export function parseEmrId(raw: string): ParsedEmrId {
  const trimmed = (raw ?? '').trim()
  if (!trimmed) {
    return { type: 'unknown', id: '', isValid: false, raw }
  }
  // 同字符串能匹配多种类型时，取第一条；规则按"特异性高→低"排序即可。
  for (const { type, re } of PATTERNS) {
    if (re.test(trimmed)) {
      return { type, id: trimmed, isValid: true, raw }
    }
  }
  return { type: 'unknown', id: trimmed, isValid: false, raw }
}

/** 批量解析：按空白 / 换行 / 逗号 / 分号拆分；空项跳过。 */
export function parseEmrIds(raw: string): ParsedEmrId[] {
  const items = (raw ?? '')
    .split(/[\s,;]+/)
    .map((s) => s.trim())
    .filter((s) => s.length > 0)
  return items.map(parseEmrId)
}