# 测试场景

## 场景 1 · 待确认

    名称：路径 1 · return 'INVALID_QUANTITY'
    函数：business.py / reserve
    源码版本：upload:7:v3:cd3c11f2915821f1f8137038cc585563
    生成方式：规则 + AI
    触发条件：quantity <= 0 成立
    输入：{"quantity": 0, "stock": 1}
    当前行为：return 'INVALID_QUANTITY'
    业务预期：无效的数量
    规则说明：
    第 30 行 quantity <= 0 成立
    源码依据：第 30–31 行
        if quantity <= 0:
            return "INVALID_QUANTITY"

## 场景 2 · 待确认

    名称：路径 2 · return 'OUT_OF_STOCK'
    函数：business.py / reserve
    源码版本：upload:7:v3:cd3c11f2915821f1f8137038cc585563
    生成方式：规则 + AI
    触发条件：quantity <= 0 不成立 且 quantity > stock 成立
    输入：{"quantity": 1, "stock": 0}
    当前行为：return 'OUT_OF_STOCK'
    业务预期：库存不足
    规则说明：
    第 30 行 quantity <= 0 不成立
    第 32 行 quantity > stock 成立
    源码依据：第 30–33 行
        if quantity <= 0:
            return "INVALID_QUANTITY"
        if quantity > stock:
            return "OUT_OF_STOCK"

## 场景 3 · 待确认

    名称：路径 3 · return 'RESERVED'
    函数：business.py / reserve
    源码版本：upload:7:v3:cd3c11f2915821f1f8137038cc585563
    生成方式：规则 + AI
    触发条件：quantity <= 0 不成立 且 quantity > stock 不成立
    输入：{"quantity": 1, "stock": 1}
    当前行为：return 'RESERVED'
    业务预期：库存过多
    规则说明：
    第 30 行 quantity <= 0 不成立
    第 32 行 quantity > stock 不成立
    源码依据：第 30–34 行
        if quantity <= 0:
            return "INVALID_QUANTITY"
        if quantity > stock:
            return "OUT_OF_STOCK"
        return "RESERVED"
