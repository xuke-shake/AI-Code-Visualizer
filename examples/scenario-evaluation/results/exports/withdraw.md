# 测试场景

## 场景 1 · 待确认

    名称：路径 1 · return 'FROZEN'
    函数：business.py / withdraw
    源码版本：upload:5:v3:cd3c11f2915821f1f8137038cc585563
    生成方式：本地规则
    触发条件：frozen 成立
    输入：{"frozen": true, "amount": 1, "balance": 1}
    当前行为：return 'FROZEN'
    业务预期：
    规则说明：
    第 20 行 frozen 成立
    源码依据：第 20–21 行
        if frozen:
            return "FROZEN"

## 场景 2 · 待确认

    名称：路径 2 · raise ValueError('INVALID_AMOUNT')
    函数：business.py / withdraw
    源码版本：upload:5:v3:cd3c11f2915821f1f8137038cc585563
    生成方式：本地规则
    触发条件：frozen 不成立 且 amount <= 0 成立
    输入：{"frozen": false, "amount": 0, "balance": 1}
    当前行为：raise ValueError('INVALID_AMOUNT')
    业务预期：
    规则说明：
    第 20 行 frozen 不成立
    第 22 行 amount <= 0 成立
    源码依据：第 20–23 行
        if frozen:
            return "FROZEN"
        if amount <= 0:
            raise ValueError("INVALID_AMOUNT")

## 场景 3 · 待确认

    名称：路径 3 · return 'INSUFFICIENT_FUNDS'
    函数：business.py / withdraw
    源码版本：upload:5:v3:cd3c11f2915821f1f8137038cc585563
    生成方式：本地规则
    触发条件：frozen 不成立 且 amount <= 0 不成立 且 amount > balance 成立
    输入：{"frozen": false, "amount": 1, "balance": 0}
    当前行为：return 'INSUFFICIENT_FUNDS'
    业务预期：
    规则说明：
    第 20 行 frozen 不成立
    第 22 行 amount <= 0 不成立
    第 24 行 amount > balance 成立
    源码依据：第 20–25 行
        if frozen:
            return "FROZEN"
        if amount <= 0:
            raise ValueError("INVALID_AMOUNT")
        if amount > balance:
            return "INSUFFICIENT_FUNDS"

## 场景 4 · 待确认

    名称：路径 4 · return 'APPROVED'
    函数：business.py / withdraw
    源码版本：upload:5:v3:cd3c11f2915821f1f8137038cc585563
    生成方式：本地规则
    触发条件：frozen 不成立 且 amount <= 0 不成立 且 amount > balance 不成立
    输入：{"frozen": false, "amount": 1, "balance": 1}
    当前行为：return 'APPROVED'
    业务预期：
    规则说明：
    第 20 行 frozen 不成立
    第 22 行 amount <= 0 不成立
    第 24 行 amount > balance 不成立
    源码依据：第 20–26 行
        if frozen:
            return "FROZEN"
        if amount <= 0:
            raise ValueError("INVALID_AMOUNT")
        if amount > balance:
            return "INSUFFICIENT_FUNDS"
        return "APPROVED"
