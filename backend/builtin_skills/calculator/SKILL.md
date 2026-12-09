---
name: calculator
description: 四则运算与乘方计算。Use when the user asks for arithmetic, 计算, 加减乘除, or a numeric expression.
---

# calculator

做算术时**不要心算**，用脚本算，保证结果可复现：

```bash
python3 scripts/calc.py "1+2*3"
```

- 支持 `+ - * / // % **` 与括号，以及 `abs`、`round`、`min`、`max` 四个函数。
- 表达式必须作为**单个参数**传入（用引号包住）。
- 输出一行 JSON：`{"expr": "1+2*3", "value": 7}`。
- 脚本报错时把错误信息原样告诉用户，不要猜测结果。
