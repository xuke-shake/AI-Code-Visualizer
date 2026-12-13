# 测试场景

## 场景 1 · 待确认

    名称：路径 1 · return 'ALREADY_PAID'
    函数：business.py / pay
    源码版本：upload:7:v3:cd3c11f2915821f1f8137038cc585563
    生成方式：规则 + AI
    触发条件：already_paid 成立
    输入：{"already_paid": true, "cancelled": false}
    当前行为：return 'ALREADY_PAID'
    业务预期：已经付款： {"Already_paid": true, "cancelled": false}
    规则说明：
    第 38 行 already_paid 成立
    源码依据：第 38–39 行
        if already_paid:
            return "ALREADY_PAID"

## 场景 2 · 待确认

    名称：路径 2 · return 'CANCELLED'
    函数：business.py / pay
    源码版本：upload:7:v3:cd3c11f2915821f1f8137038cc585563
    生成方式：规则 + AI
    触发条件：already_paid 不成立 且 cancelled 成立
    输入：{"already_paid": false, "cancelled": true}
    当前行为：return 'CANCELLED'
    业务预期：已经付款： {"Already_paid": false, "cancelled": true}
    规则说明：
    第 38 行 already_paid 不成立
    第 40 行 cancelled 成立
    源码依据：第 38–41 行
        if already_paid:
            return "ALREADY_PAID"
        if cancelled:
            return "CANCELLED"

## 场景 3 · 待确认

    名称：路径 3 · return 'PAID'
    函数：business.py / pay
    源码版本：upload:7:v3:cd3c11f2915821f1f8137038cc585563
    生成方式：规则 + AI
    触发条件：already_paid 不成立 且 cancelled 不成立
    输入：{"already_paid": false, "cancelled": false}
    当前行为：return 'PAID'
    业务预期：已经付款： {"Already_paid": false, "cancelled": false}
    规则说明：
    第 38 行 already_paid 不成立
    第 40 行 cancelled 不成立
    源码依据：第 38–42 行
        if already_paid:
            return "ALREADY_PAID"
        if cancelled:
            return "CANCELLED"
        return "PAID"
