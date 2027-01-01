"""Deterministic synthetic background, independent of questions or labels."""
def background(n: int) -> list[str]:
    if type(n) is not int or not 0 <= n <= 20000:
        raise ValueError("参数超出范围")

    colors = ("浅青", "米白", "银灰", "暖黄", "深蓝", "墨绿", "浅粉", "灰蓝", "哑白", "淡紫", "橘红", "青灰")
    nums = ("两", "三", "四", "五", "六", "七", "八", "九", "十", "十二", "十五", "十八", "二十", "二十四")

    def pick(seq, j):
        return seq[j % len(seq)]

    out = []
    for i in range(n):
        code = f"BG{i:05d}"
        t = i % 12
        k = i // 12
        color = pick(colors, k + t)
        q = pick(nums, k + 2 * t)

        if t == 0:
            adj = pick(("哑光", "柔光", "细纹", "素面", "亮面"), k + 1)
            obj = pick(("展架", "展台", "展柜", "展板"), k + 2)
            spot = pick(("展厅入口", "展台一侧", "通道转角", "主展墙前"), k + 3)
            s = f"展览筹备计划将{color}{adj}展板移入{spot}，并确认{q}件{obj}的摆放顺序。"
        elif t == 1:
            adj = pick(("柔光", "哑光", "细纹", "素面", "透明"), k + 1)
            obj = pick(("封面", "内页", "腰封", "样张"), k + 2)
            s = f"印刷安排已确认，{color}{adj}{obj}只印单面，取消多余覆膜工序并核对{q}页的页码。"
        elif t == 2:
            adj = pick(("加厚", "圆角", "磨砂", "细纹", "轻质"), k + 1)
            s = f"样机检修尚未完成，{color}{adj}外壳暂不拆装，待确认{q}处松动位置后再继续。"
        elif t == 3:
            adj = pick(("加厚", "带盖", "轻质", "硬质", "双面"), k + 1)
            s = f"货运计划延期，原定{color}{adj}周转箱暂不发出，待确认{q}张运单后再安排装车。"
        elif t == 4:
            adj = pick(("哑光", "半透明", "细纹", "素面", "雾面"), k + 1)
            s = f"花艺布置已取消，{color}{adj}花器不再入场，目前仅保留{q}份草稿供后续确认。"
        elif t == 5:
            adj = pick(("加厚", "可折叠", "哑光", "细纹", "轻质"), k + 1)
            s = f"布景搭建延期，原定{color}{adj}背景板不进场，仅留{q}份草稿并重新确认尺寸。"
        elif t == 6:
            adj = pick(("哑光", "圆角", "细纹", "素面", "加厚"), k + 1)
            s = f"样本编号已整理完成，{color}{adj}签条逐件贴好，暂不补印缺失的{q}张标签。"
        elif t == 7:
            adj = pick(("细纹", "素面", "单色", "哑光", "薄型"), k + 1)
            s = f"绘图工作按计划推进，{color}{adj}草图尚未定稿，暂不删除{q}张旧底图。"
        elif t == 8:
            adj = pick(("柔光", "磨砂", "可调", "轻质", "暖光"), k + 1)
            s = f"灯光调试已确认，{color}{adj}灯位暂不移动，演出排练前再核对{q}次亮度。"
        elif t == 9:
            adj = pick(("加厚", "哑光", "素面", "细纹", "圆角"), k + 1)
            s = f"档案整理已完成，{color}{adj}档案盒按序归架，暂不外借并核对{q}份目录。"
        elif t == 10:
            adj = pick(("可折叠", "轻质", "加厚", "圆角", "素面"), k + 1)
            s = f"演出排练计划不变，{color}{adj}道具箱暂不调整，确认走位后再补录{q}条场记。"
        else:
            adj = pick(("哑光", "细纹", "素面", "半透明", "加厚"), k + 1)
            s = f"打样计划延期，{color}{adj}纸样暂不送印，待确认{q}处色差后再安排补样。"

        out.append(f"{code} {s}")
    return out
