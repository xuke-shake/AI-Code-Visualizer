# 测试场景

## 场景 1 · 待确认

    名称：路径 1 · return 'USER_NOT_FOUND'
    函数：business.py / login
    源码版本：upload:7:v3:cd3c11f2915821f1f8137038cc585563
    生成方式：规则 + AI
    触发条件：not account_found 成立
    输入：{"account_found": false, "password_matches": false}
    当前行为：return 'USER_NOT_FOUND'
    业务预期：用户未找到账户。
    规则说明：
    第 2 行 not account_found 成立
    源码依据：第 2–3 行
        if not account_found:
            return "USER_NOT_FOUND"

## 场景 2 · 待确认

    名称：路径 2 · return 'WRONG_PASSWORD'
    函数：business.py / login
    源码版本：upload:7:v3:cd3c11f2915821f1f8137038cc585563
    生成方式：规则 + AI
    触发条件：not account_found 不成立 且 not password_matches 成立
    输入：{"account_found": true, "password_matches": false}
    当前行为：return 'WRONG_PASSWORD'
    业务预期：账户已存在，但密码匹配错误。
    规则说明：
    第 2 行 not account_found 不成立
    第 4 行 not password_matches 成立
    源码依据：第 2–5 行
        if not account_found:
            return "USER_NOT_FOUND"
        if not password_matches:
            return "WRONG_PASSWORD"

## 场景 3 · 待确认

    名称：路径 3 · return 'OK'
    函数：business.py / login
    源码版本：upload:7:v3:cd3c11f2915821f1f8137038cc585563
    生成方式：规则 + AI
    触发条件：not account_found 不成立 且 not password_matches 不成立
    输入：{"account_found": true, "password_matches": true}
    当前行为：return 'OK'
    业务预期：用户未找到账户，但密码匹配正确。
    规则说明：
    第 2 行 not account_found 不成立
    第 4 行 not password_matches 不成立
    源码依据：第 2–6 行
        if not account_found:
            return "USER_NOT_FOUND"
        if not password_matches:
            return "WRONG_PASSWORD"
        return "OK"
