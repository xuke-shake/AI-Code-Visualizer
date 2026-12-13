import type { Scenario } from '@/api/scenarios'

// Only give the teaching examples business-specific labels. Preserve other projects' identifiers.
const exampleSignatures = new Set([
  'def login(account_found: bool, password_matches: bool):',
  'def register(duplicate: bool, age: int):',
  'def withdraw(frozen: bool, amount: int, balance: int):',
  'def reserve(quantity: int, stock: int):',
  'def pay(already_paid: bool, cancelled: bool):',
  'def coupon(expired: bool, total: int):',
])
function isBusinessExample(source: Scenario['source']) {
  return (
    source.file === 'business.py' && exampleSignatures.has(source.code.split('\n', 1)[0].trim())
  )
}

const outcomes: Record<string, string> = {
  USER_NOT_FOUND: '用户不存在',
  WRONG_PASSWORD: '密码错误',
  OK: '成功',
  DUPLICATE: '重复注册',
  UNDERAGE: '年龄未达要求',
  INVALID_AGE: '年龄无效',
  CREATED: '创建成功',
  FROZEN: '账户被冻结',
  INVALID_AMOUNT: '金额无效',
  INSUFFICIENT_FUNDS: '余额不足',
  APPROVED: '申请通过',
  INVALID_QUANTITY: '数量无效',
  OUT_OF_STOCK: '库存不足',
  RESERVED: '预订成功',
  ALREADY_PAID: '订单已支付',
  CANCELLED: '订单已取消',
  PAID: '支付成功',
  EXPIRED: '优惠券已过期',
  BELOW_MINIMUM: '未达使用门槛',
  APPLIED: '已使用优惠券',
}
const names: Record<string, string> = {
  account_found: '账号存在',
  password_matches: '密码匹配',
  duplicate: '账号重复',
  age: '年龄',
  frozen: '账户冻结',
  amount: '提现金额',
  balance: '余额',
  quantity: '预订数量',
  stock: '库存',
  already_paid: '已经付款',
  cancelled: '订单已取消',
  expired: '优惠券过期',
  total: '消费金额',
}
const label = (key: string, example: boolean) =>
  example && Object.hasOwn(names, key) ? names[key] : key
const inverted: Record<string, string> = {
  '<': '>=',
  '>': '<=',
  '==': '!=',
  '!=': '==',
  '>=': '<',
  '<=': '>',
}
const comparison: Record<string, string> = {
  '<': '小于',
  '>': '大于',
  '<=': '不超过',
  '>=': '不低于',
  '==': '等于',
  '!=': '不等于',
}

export function titleOf(item: Scenario) {
  const { title } = item.fields
  if (!/^路径 \d+ · /.test(title)) return title
  const code = item.source.behavior.match(/^(?:return |raise \w+\()(['"])([A-Z_]+)\1\)?$/)?.[2]
  if (isBusinessExample(item.source)) {
    if (code === 'OK' && item.source.name === 'login') return '登录成功'
    if (code && outcomes[code]) return outcomes[code]
  }
  return title.replace(/ · return /, ' · 返回 ')
}

export function friendlyInputs(raw: string, source: Scenario['source']) {
  const example = isBusinessExample(source)
  try {
    const value = JSON.parse(raw)
    if (!value || Array.isArray(value) || typeof value !== 'object') return raw
    const entries = Object.entries(value)
    if (!entries.length || entries.some(([, v]) => typeof v === 'object')) return raw
    return entries
      .map(
        ([k, v]) =>
          label(k, example) + '：' + (v === true ? '是' : v === false ? '否' : JSON.stringify(v)),
      )
      .join('　')
  } catch {
    return raw
  }
}

export function triggerOf(item: Scenario) {
  if (item.fields.condition !== item.canonical || !item.source.steps.length)
    return item.fields.condition
  const example = isBusinessExample(item.source)
  return item.source.steps
    .map(({ test, taken }) => {
      const flag = test.match(/^(not )?(\w+)$/)
      if (example && flag && Object.hasOwn(names, flag[2]))
        return label(flag[2], example) + '：' + (!!flag[1] !== taken ? '是' : '否')
      const parts = test.match(/^(\w+) (<=|>=|==|!=|<|>) (\w+)$/)
      if (parts)
        return (
          label(parts[1], example) +
          comparison[taken ? parts[2] : inverted[parts[2]]] +
          label(parts[3], example)
        )
      return test + (taken ? ' 成立' : ' 不成立')
    })
    .join('，')
}
