# 连接器针号依据：JST XH 系列 4 芯

本文记录"PCB 焊盘号 ↔ 实物 cavity 号"这一层证据。EDA 只能证明逻辑引脚号与焊盘号，
实物 cavity 号必须来自厂商资料；本文的每一条都能在 JST 官方数据手册的对应页回查。

- 料号：**B4B-XH-A**（板端直插、顶插型 4 芯排针）/ **XHP-4**（线束端 XH 胶壳）
- 系列：JST XH，2.5 mm 节距，额定 3 A AC/DC、250 V AC/DC（AWG #22）
- 资料：JST《XH CONNECTOR》英文数据手册，9 页
  <https://www.jst-mfg.com/product/pdf/eng/eXH.pdf>
- 本地留档：`runs/datasheet/eXH.pdf`（不入库，避免再分发厂商文件；下载命令见文末）

## 1. 数据手册里的三条原始事实

| 编号 | 出处 | 原始标注 | 观察方向 |
| --- | --- | --- | --- |
| F1 | p.2 "PC board layout and Assembly layout" | 图注：*"The PC board layout figure shown is viewed from the connector mounting surface."* 图内 **No. 1 circuit** 标在 4 孔排列的**右端**（紧邻 φ1.1 防呆凸台孔，凸台中心距 1 脚 1.6 mm） | 安装面（元件面） |
| F2 | p.5 "Header / Top entry type <3 circuits or more>" | 器件正视图，**No. 1 circuit** 引线指向**右端**的那根针 | 正视（插合方向） |
| F3 | p.4 "Housing <2 to 16, 20 circuits>" | 胶壳图，**No. 1 circuit** 标在**右端** | 插合面 |

![JST XH p.2 PCB layout](img/jst-xh-p2-pcb-layout.png)
![JST XH p.5 header](img/jst-xh-p5-header.png)
![JST XH p.4 housing](img/jst-xh-p4-housing.png)

三张图给出的 1 脚位置一致，说明**同一个物理端**在安装面/插合面视图里都在右端。

## 2. 由此得到的映射

| 物理 cavity | 板端 PCB 焊盘 | 线束端 cavity | 线束导线 |
| --- | --- | --- | --- |
| 1 | 1 | 1 | W1 |
| 2 | 2 | 2 | W2 |
| 3 | 3 | 3 | W3 |
| 4 | 4 | 4 | W4 |

即：`cavity n ↔ pad n ↔ wire Wn`，观察方向统一为**安装面 / 插合面**。

## 3. 视角陷阱（本项目真实存在的一处风险）

同一零件从**导线进入面（wire side）**看，左右是镜像的：面对 XHP-4 的导线进入面时，
cavity 1 落在与插合面视图相反的一端。工单如果写"按线侧看第 2、3 脚互换"，
必须先换算观察方向，否则会把 1/4 脚读成 4/1 脚，改针方案整体错位。

`pintable/harness_side.csv` 把这一点写成两行显式记录；
`tools/check_evidence.py` 的 E6 只认"安装面视图"这一个方向。

## 4. 本项目封装的取舍（已声明的简化）

- `fixtures/designs/*.json` 里的 `JST_XH_B4B-XH-A` 是**简化 4 焊盘通孔封装**：
  焊盘 1 放在安装面视图右端（与 F1/F2 一致），节距 98.425 mil（2.50 mm），
  焊盘 70 mil、通孔 40 mil（对应 JST 的 φ0.9 +0.1/0）。
- **未建模**：p.2 图中 φ1.1 的防呆凸台孔、外壳外框与丝印。正式投产必须改用厂商 land pattern。
- 因此本仓库的封装只用于"针号 + 网表"证据，不能直接拿去打板。

## 5. 还缺什么（待实测）

数据手册只能证明"厂商定义的 1 脚在哪一端"。要证明**这块板上的焊盘 1 与实物 cavity 1
真的通断一致**，需要实物 + 万用表：在断开的线束两端逐针测通断，或用测试夹具做
A1→B1…A4→B4 的连续性检查。本轮没有实物，这一项记为**待确认**，不写成已验证。

## 6. 复现下载

```powershell
curl.exe -L -A "Mozilla/5.0" -o runs/datasheet/eXH.pdf `
  https://www.jst-mfg.com/product/pdf/eng/eXH.pdf
python -c "import fitz; d=fitz.open('runs/datasheet/eXH.pdf'); print(d.page_count)"
# 期望输出 9
```
