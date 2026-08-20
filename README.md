# Stock Tray - Windows 任务栏股票行情

紧贴 Windows 任务栏顶部的实时股票行情条，支持港股、美股，全时段（盘前/盘中/盘后/夜盘）。

## 功能

- 任务栏上方显示主股票实时价格 + 涨跌幅 + 市场时段标签
- 单击展开详情窗：100日K线 + MACD(12,26,9)
- 盘前/盘后/夜盘延伸价格自动切换显示
- 可拖动详情浮窗
- 右键菜单：刷新 / 设置 / 退出

## 数据源

- 实时行情：腾讯证券（无需 Key）
- 历史K线 + MACD：[Alpha Vantage](https://www.alphavantage.co/support/#api-key)（免费 Key，25次/天）

## 股票代码格式

| 市场 | 格式 | 示例 |
|------|------|------|
| 美股 | `usXXXX` | `usAAPL` `usTSLA` `usSNDK` |
| 港股 | `hkXXXXX` | `hk00700` `hk09988` |

## 运行

```bash
pip install pystray Pillow
python stock_tray.py
```

或直接运行 `StockTray.exe`（无需 Python 环境）。
