# Harness CI 展示站

[打开 GitHub Pages](https://pluto566.github.io/board-harness-compat-workflow/) · [查看站点源文件](https://github.com/pluto566/board-harness-compat-workflow/tree/gh-pages)

站点是静态 HTML、CSS 和 JavaScript，无构建步骤。浏览器读取同目录的 `cases.json`，展示三份冻结工单的设计级结论。浏览器不上传工程，不调用模型，也不做实物通断判定。

## 本地预览

在仓库根目录运行下列命令，然后打开 <http://127.0.0.1:8763/>。直接双击网页时，浏览器可能拦截案例文件读取。

```powershell
python -B -m unittest tests.test_showcase tests.test_solver_eda -v
python -B -m http.server 8763 --bind 127.0.0.1 --directory site
```

## 更新材料

- `site/cases.json` 按主板 1 至 4 号针的顺序列出子板端目标孔位。测试会用独立针表和复核器检查信号、线序、移动端子数与结论。
- `site/example/` 保留以下命令生成的两份 HTML 原件。更新前核对工单、独立复核和报告内容是否适合公开。仅使用公开样例。
- `assembly.webp` 是四芯线束的概念渲染图，不提供实物读针依据。`display.woff2` 是 [Noto Sans SC](https://github.com/google/fonts/tree/main/ofl/notosanssc) 的站点字符子集，许可见 `site/OFL.txt`。新增字符可用系统字体显示。

```powershell
python -B -m harness report --case cases/case02_repin.json --out-dir out/showcase-report
```

## 发布

GitHub Pages 从 `gh-pages` 根目录发布。修改并提交站点源码后，可按以下步骤将当前提交的 `site/` 单独发布到公开仓库。发布前检查文件清单和移动端演示，保留远端已有历史。

```powershell
git ls-tree -r --name-only HEAD:site
git subtree push --prefix=site origin gh-pages
gh api repos/pluto566/board-harness-compat-workflow/pages --jq '{html_url,status,source}'
```
