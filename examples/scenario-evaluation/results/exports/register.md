# 测试场景

## 场景 1 · 待确认

    名称：路径 1 · return 'DUPLICATE'
    函数：business.py / register
    源码版本：upload:5:v3:cd3c11f2915821f1f8137038cc585563
    生成方式：本地规则
    触发条件：duplicate 成立
    输入：{"duplicate": true, "age": 1}
    当前行为：return 'DUPLICATE'
    业务预期：
    规则说明：
    第 10 行 duplicate 成立
    源码依据：第 10–11 行
        if duplicate:
            return "DUPLICATE"

## 场景 2 · 待确认

    名称：路径 2 · return 'UNDERAGE'
    函数：business.py / register
    源码版本：upload:5:v3:cd3c11f2915821f1f8137038cc585563
    生成方式：本地规则
    触发条件：duplicate 不成立 且 age < 18 成立
    输入：{"duplicate": false, "age": 17}
    当前行为：return 'UNDERAGE'
    业务预期：
    规则说明：
    第 10 行 duplicate 不成立
    第 12 行 age < 18 成立
    源码依据：第 10–13 行
        if duplicate:
            return "DUPLICATE"
        if age < 18:
            return "UNDERAGE"

## 场景 3 · 待确认

    名称：路径 3 · raise ValueError('INVALID_AGE')
    函数：business.py / register
    源码版本：upload:5:v3:cd3c11f2915821f1f8137038cc585563
    生成方式：本地规则
    触发条件：duplicate 不成立 且 age < 18 不成立 且 age > 120 成立
    输入：{"duplicate": false, "age": 121}
    当前行为：raise ValueError('INVALID_AGE')
    业务预期：
    规则说明：
    第 10 行 duplicate 不成立
    第 12 行 age < 18 不成立
    第 14 行 age > 120 成立
    源码依据：第 10–15 行
        if duplicate:
            return "DUPLICATE"
        if age < 18:
            return "UNDERAGE"
        if age > 120:
            raise ValueError("INVALID_AGE")

## 场景 4 · 待确认

    名称：路径 4 · return 'CREATED'
    函数：business.py / register
    源码版本：upload:5:v3:cd3c11f2915821f1f8137038cc585563
    生成方式：本地规则
    触发条件：duplicate 不成立 且 age < 18 不成立 且 age > 120 不成立
    输入：{"duplicate": false, "age": 18}
    当前行为：return 'CREATED'
    业务预期：
    规则说明：
    第 10 行 duplicate 不成立
    第 12 行 age < 18 不成立
    第 14 行 age > 120 不成立
    源码依据：第 10–16 行
        if duplicate:
            return "DUPLICATE"
        if age < 18:
            return "UNDERAGE"
        if age > 120:
            raise ValueError("INVALID_AGE")
        return "CREATED"
