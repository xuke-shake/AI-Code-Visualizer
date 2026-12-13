# 测试场景

## 场景 1 · 待确认

    名称：路径 1 · return 'EXPIRED'
    函数：business.py / coupon
    源码版本：upload:7:v3:cd3c11f2915821f1f8137038cc585563
    生成方式：规则 + AI
    触发条件：expired 成立
    输入：{"expired": true, "total": 1}
    当前行为：return 'EXPIRED'
    业务预期：缺乏业务预期建议
    规则说明：
    第 46 行 expired 成立
    源码依据：第 46–47 行
        if expired:
            return "EXPIRED"

## 场景 2 · 待确认

    名称：路径 2 · return 'BELOW_MINIMUM'
    函数：business.py / coupon
    源码版本：upload:7:v3:cd3c11f2915821f1f8137038cc585563
    生成方式：规则 + AI
    触发条件：expired 不成立 且 total < 100 成立
    输入：{"expired": false, "total": 99}
    当前行为：return 'BELOW_MINIMUM'
    业务预期：缺乏业务预期建议
    规则说明：
    第 46 行 expired 不成立
    第 48 行 total < 100 成立
    源码依据：第 46–49 行
        if expired:
            return "EXPIRED"
        if total < 100:
            return "BELOW_MINIMUM"

## 场景 3 · 待确认

    名称：路径 3 · return 'APPLIED'
    函数：business.py / coupon
    源码版本：upload:7:v3:cd3c11f2915821f1f8137038cc585563
    生成方式：规则 + AI
    触发条件：expired 不成立 且 total < 100 不成立
    输入：{"expired": false, "total": 100}
    当前行为：return 'APPLIED'
    业务预期：缺乏业务预期建议
    规则说明：
    第 46 行 expired 不成立
    第 48 行 total < 100 不成立
    源码依据：第 46–50 行
        if expired:
            return "EXPIRED"
        if total < 100:
            return "BELOW_MINIMUM"
        return "APPLIED"
