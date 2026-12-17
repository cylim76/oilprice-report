# 油价日报网页

**[查看最新油价报表](https://cylim76.github.io/oilprice-report/)**（手机可直接打开，无需登录）

GitHub Actions 每天北京时间 17:23 直接采集公开行情，生成单个 `index.html` 并发布到 GitHub Pages。也可在 Actions 页手动运行 `Oil Price Static Report`。报表包含韩文原油价格图、价格表、同比及天津 0 号柴油走势。页面同时显示 EIA 的实际发布日期和报表生成时间。

采集和报表均在 GitHub 托管环境运行，无需数据库、邮件服务或内网访问。行情只在本次运行的内存中保留。价格来自 [EIA](https://www.eia.gov/dnav/pet/hist/RBRTED.htm)、[Opinet](https://www.opinet.co.kr/glopcoilSelect.do)和[天津市发展改革委](https://fzgg.tj.gov.cn/xxfb/tzggx/)。天津官方历史不可用时，使用[油价通](https://9662.net/tianjin/n0.html)并在报表内注明。

本地运行：

```sh
python -m pip install -r requirements.txt
python -m unittest oilprice.test_static_report
python -m oilprice.static_report --output site/index.html
```

默认从 EIA 公开历史页面获取现货报价。可选的 `EIA_API_KEY` 可配置为 GitHub Actions 仓库 Secret，以改用现货 API。只需要在 GitHub Pages 设置中选择 **GitHub Actions** 作为发布来源。
