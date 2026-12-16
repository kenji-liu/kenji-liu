# -*- coding: utf-8 -*-
"""
水土保持構造物 FreeCAD FEM 分析腳本：防砂壩、固床工
=====================================================

用法
  1. FreeCAD GUI：巨集 → 執行巨集，選這個檔案
  2. FreeCAD Python 主控台：exec(open(r"路徑/swc_structure_fem.py", encoding="utf-8").read())
  3. Claude Desktop + freecad-mcp：請 Claude 用 execute_code 執行本檔內容
  4. 命令列（不開 GUI）：freecadcmd swc_structure_fem.py

只要改下面「參數設定」這一段。
  - 長度單位用 m，力用 kN，腳本內部會換算成 FreeCAD 的 mm、N、MPa。
  - 求解器為 CalculiX，屬於線彈性分析，不考慮混凝土開裂和材料非線性。
    判讀時請拿「最大主拉應力」和混凝土開裂強度比較。

輸出（放在 OUT_DIR）
  - <名稱>.FCStd      FreeCAD 模型，可以開來看應力雲圖
  - <名稱>_summary.json  應力、位移和穩定檢核的摘要
  - <名稱>_nodes.csv     各節點的位移與應力
"""

import os
import math
import json

import FreeCAD as App
import Part
import ObjectsFem

# =============================================================
# 參數設定
# =============================================================
STRUCTURE = "dam"          # "dam" = 防砂壩；"groundsill" = 拱型預鑄固床工

OUT_DIR = os.path.join(os.path.expanduser("~"), "swc_fem_output")

# ---- 共用物理常數 ----
GAMMA_W = 9.81             # 水單位重 kN/m3
GAMMA_C = 23.5             # 混凝土單位重 kN/m3
CONCRETE = {
    "fc": 21.0,            # 抗壓強度 MPa（210 kgf/cm2）
    "E": 21500.0,          # 彈性模數 MPa（約 4700*sqrt(fc)）
    "nu": 0.2,
    "density": 2400.0,     # kg/m3
}
MESH_SIZE = 0.25           # 最大網格尺寸 m（做收斂測試時改成 0.15、0.10 比較）

# ---- 防砂壩（重力式，斷面為梯形） ----
DAM = {
    "H": 5.0,              # 壩高 m（自壩基起算）
    "b": 1.5,              # 壩頂寬 m
    "n_up": 0.5,           # 上游面坡度（水平:垂直 = n_up:1）
    "n_dn": 0.2,           # 下游面坡度
    "L": 4.0,              # 分析段長度 m（沿壩軸，用來代表單位長度）
    "h_over": 1.2,         # 溢流水深 m（設計洪水位到壩頂的高度）
    "H_sed": 5.0,          # 上游淤砂高度 m（0 代表空庫）
    "gamma_sub": 10.0,     # 淤砂浸水單位重 kN/m3
    "Ce": 0.4,             # 淤砂土壓係數
    "uplift": 1.0 / 3.0,   # 揚壓力係數（依規範或設計準則調整）
    "f_base": 0.7,         # 壩基摩擦係數
    "q_allow": 300.0,      # 地基容許承載力 kN/m2
    "impact_kN": 0.0,      # 土石流或巨石撞擊集中力 kN（0 代表不考慮）
    "n_strips": 10,        # 上游面分條數，用分條等值壓力逼近三角形水壓
}

# ---- 拱型預鑄固床工（單一預鑄塊） ----
GS = {
    "W": 1.5,              # 順流向寬度 m
    "L": 2.0,              # 橫流向長度 m
    "T": 1.0,              # 塊體高度 m
    "arch_span": 1.0,      # 底部拱跨 m（沿 L 方向開口）
    "arch_rise": 0.4,      # 拱高 m
    "hole_d": 0.15,        # 垂直透水孔直徑 m（0 代表不開孔）
    "hole_nx": 2,          # 透水孔排列：順流向的數量
    "hole_ny": 3,          # 透水孔排列：橫流向的數量
    "V": 4.0,              # 設計流速 m/s（取自 HEC-RAS 或 CCHE2D）
    "h": 1.5,              # 設計水深 m（塊頂以上）
    "Cd": 1.5,             # 拖曳力係數
    "impact_kN": 30.0,     # 塊石撞擊集中力 kN（作用在上游面頂緣）
}

# =============================================================
# 工具函式
# =============================================================
M = 1000.0                 # m 換成 mm


def kpa_to_mpa(p_kpa):
    return p_kpa / 1000.0


def set_quantity(obj, prop, value, unit):
    """FreeCAD 0.2x 有些屬性是 float，1.x 改成 Quantity，兩種都處理。"""
    try:
        setattr(obj, prop, "{} {}".format(value, unit))
    except Exception:
        setattr(obj, prop, value)


def face_normal(face):
    u0, u1, v0, v1 = face.ParameterRange
    return face.normalAt((u0 + u1) / 2.0, (v0 + v1) / 2.0)


def faces_where(shape, cond):
    """回傳符合條件的面名稱清單，例如 ["Face3", ...]。"""
    names = []
    for i, f in enumerate(shape.Faces):
        if cond(f, face_normal(f), f.CenterOfMass):
            names.append("Face{}".format(i + 1))
    return names


def new_analysis(doc, shape_obj):
    analysis = ObjectsFem.makeAnalysis(doc, "Analysis")
    make_solver = (getattr(ObjectsFem, "makeSolverCalculiXCcxTools", None)    # FreeCAD 1.1 以後
                   or getattr(ObjectsFem, "makeSolverCalculixCcxTools"))      # FreeCAD 0.20 到 1.0
    solver = make_solver(doc, "CalculiX")
    solver.AnalysisType = "static"
    try:
        solver.GeometricalNonlinearity = "linear"     # FreeCAD 1.0 以前
    except TypeError:
        solver.GeometricalNonlinearity = False        # 新版改成布林值
    analysis.addObject(solver)

    mat = ObjectsFem.makeMaterialSolid(doc, "Concrete")
    m = mat.Material
    m["Name"] = "Concrete"
    m["YoungsModulus"] = "{} MPa".format(CONCRETE["E"])
    m["PoissonRatio"] = str(CONCRETE["nu"])
    m["Density"] = "{} kg/m^3".format(CONCRETE["density"])
    mat.Material = m
    analysis.addObject(mat)

    sw = ObjectsFem.makeConstraintSelfWeight(doc, "SelfWeight")
    if hasattr(sw, "GravityDirection"):               # 新版
        sw.GravityDirection = App.Vector(0, 0, -1)
    else:                                             # FreeCAD 1.0 以前
        sw.Gravity_x, sw.Gravity_y, sw.Gravity_z = 0.0, 0.0, -1.0
    analysis.addObject(sw)

    mesh = ObjectsFem.makeMeshGmsh(doc, "Mesh")
    mesh.Shape = shape_obj
    set_quantity(mesh, "CharacteristicLengthMax", MESH_SIZE * M, "mm")
    mesh.ElementOrder = "2nd"
    mesh.SecondOrderLinear = True     # 二次元素中間節點不貼曲面，避免拱面出現負 Jacobian
    analysis.addObject(mesh)
    return analysis, solver, mesh


def add_fixed(doc, analysis, obj, faces, name="Fixed"):
    c = ObjectsFem.makeConstraintFixed(doc, name)
    c.References = [(obj, tuple(faces))]
    analysis.addObject(c)
    return c


def add_pressure(doc, analysis, obj, faces, p_kpa, name):
    c = ObjectsFem.makeConstraintPressure(doc, name)
    c.References = [(obj, tuple(faces))]
    set_quantity(c, "Pressure", kpa_to_mpa(p_kpa), "MPa")
    c.Reversed = False            # 正值代表壓向構造物
    analysis.addObject(c)
    return c


def add_force(doc, analysis, obj, faces, f_kN, direction_edge_ref, name):
    c = ObjectsFem.makeConstraintForce(doc, name)
    c.References = [(obj, tuple(faces))]
    set_quantity(c, "Force", f_kN * 1000.0, "N")
    c.Direction = direction_edge_ref
    c.Reversed = False
    analysis.addObject(c)
    return c


def mesh_and_solve(doc, analysis, solver, mesh):
    from femmesh.gmshtools import GmshTools
    err = GmshTools(mesh).create_mesh()
    if err:
        print("Gmsh 訊息：", err)
    doc.recompute()
    print("網格：節點 {}，元素 {}".format(mesh.FemMesh.NodeCount,
                                     mesh.FemMesh.VolumeCount))

    from femtools import ccxtools
    fea = ccxtools.FemToolsCcx(analysis, solver)
    fea.purge_results()
    fea.update_objects()
    fea.setup_working_dir(os.path.join(OUT_DIR, "ccx_" + doc.Name))
    fea.setup_ccx()
    msg = fea.check_prerequisites()
    if msg:
        raise RuntimeError("分析前檢查失敗：" + msg)
    fea.write_inp_file()
    fea.ccx_run()
    fea.load_results()
    for o in analysis.Group:
        if o.isDerivedFrom("Fem::FemResultObject"):
            return o
    raise RuntimeError("CalculiX 沒有產生結果，請查看 ccx 工作目錄內的 .inp 與 log")


def summarize(doc, res, extra):
    disp = list(res.DisplacementLengths)
    vm = list(res.vonMises)
    p1 = list(res.PrincipalMax)
    p3 = list(res.PrincipalMin)
    nodes = list(res.NodeNumbers)
    i_p1 = max(range(len(p1)), key=lambda i: p1[i])
    node_pos = res.Mesh.FemMesh.Nodes if res.Mesh else {}

    ft = 0.1 * CONCRETE["fc"]            # 開裂強度粗估
    s = {
        "max_displacement_mm": max(disp),
        "max_vonMises_MPa": max(vm),
        "max_principal_tension_MPa": p1[i_p1],
        "max_principal_tension_at_m": [round(c / M, 3) for c in node_pos[nodes[i_p1]]]
        if node_pos else None,
        "max_principal_compression_MPa": min(p3),
        "concrete_ft_MPa(0.1fc)": ft,
        "tension_check": "OK" if p1[i_p1] <= ft else "NG（可能開裂，需檢討或配筋）",
        "compression_check": "OK" if -min(p3) <= 0.45 * CONCRETE["fc"] else "NG",
        "nodes": len(nodes),
    }
    s.update(extra)

    base = os.path.join(OUT_DIR, doc.Name)
    with open(base + "_summary.json", "w", encoding="utf-8") as f:
        json.dump(s, f, ensure_ascii=False, indent=2)
    with open(base + "_nodes.csv", "w", encoding="utf-8") as f:
        f.write("node,x_m,y_m,z_m,disp_mm,vonMises_MPa,P1_MPa,P3_MPa\n")
        for k, n in enumerate(nodes):
            x, y, z = node_pos[n] if node_pos else (0, 0, 0)
            f.write("{},{:.3f},{:.3f},{:.3f},{:.4f},{:.4f},{:.4f},{:.4f}\n".format(
                n, x / M, y / M, z / M, disp[k], vm[k], p1[k], p3[k]))
    doc.saveAs(base + ".FCStd")

    print("\n========== 分析結果摘要 ==========")
    for k, v in s.items():
        print("  {:<34}: {}".format(k, v))
    print("輸出位置：", OUT_DIR)
    return s


# =============================================================
# 防砂壩
# =============================================================
def dam_stability(p):
    """每公尺壩長的傳統穩定檢核（kN/m）。力矩對壩趾（下游端）取。"""
    H, b, nu, nd = p["H"], p["b"], p["n_up"], p["n_dn"]
    B = nu * H + b + nd * H
    Hw = H + p["h_over"]
    # 斷面頂點（x 正值往下游），計算面積與形心
    pts = [(0, 0), (B, 0), (B - nd * H, H), (nu * H, H)]
    A = cx = 0.0
    for (x1, z1), (x2, z2) in zip(pts, pts[1:] + pts[:1]):
        cr = x1 * z2 - x2 * z1
        A += cr
        cx += (x1 + x2) * cr
    A /= 2.0
    cx /= (6.0 * A)
    W = GAMMA_C * A
    # 上游斜面上方水重（三角形加溢流矩形）
    Wv_tri = GAMMA_W * 0.5 * nu * H * H
    Wv_rec = GAMMA_W * p["h_over"] * nu * H
    # 水平靜水壓（0 到 H 之間）
    Ph = GAMMA_W * (Hw * H - H * H / 2.0)
    zh = GAMMA_W * (Hw * H * H / 2.0 - H ** 3 / 3.0) / Ph
    # 淤砂土壓
    Hs = p["H_sed"]
    Ps = 0.5 * p["Ce"] * p["gamma_sub"] * Hs * Hs
    # 揚壓力（三角形分布：壩踵最大、壩趾為零）
    U = p["uplift"] * 0.5 * GAMMA_W * Hw * B
    xU = B / 3.0                          # 形心距壩踵 B/3

    V = W + Wv_tri + Wv_rec - U
    Hsum = Ph + Ps
    Mr = (W * (B - cx) + Wv_tri * (B - nu * H / 3.0)
          + Wv_rec * (B - nu * H / 2.0))  # 抵抗力矩（對壩趾）
    Mo = Ph * zh + Ps * Hs / 3.0 + U * (B - xU)
    x_R = (Mr - Mo) / V                   # 合力作用點距壩趾的距離
    e = B / 2.0 - x_R
    q_max = V / B * (1 + 6 * e / B)
    q_min = V / B * (1 - 6 * e / B)
    return {
        "dam_base_width_m": round(B, 3),
        "W_kN/m": round(W, 1), "P_water_kN/m": round(Ph, 1),
        "P_sed_kN/m": round(Ps, 1), "Uplift_kN/m": round(U, 1),
        "overturning_e_m": round(e, 3), "B/6_m": round(B / 6, 3),
        "overturning_check": "OK" if abs(e) <= B / 6 else "NG（合力超出中央三分之一）",
        "sliding_SF": round(p["f_base"] * V / Hsum, 2),
        "sliding_check": "OK" if p["f_base"] * V / Hsum >= 1.5 else "NG（小於 1.5）",
        "q_max_kPa": round(q_max, 1), "q_min_kPa": round(q_min, 1),
        "bearing_check": "OK" if q_max <= p["q_allow"] and q_min >= 0 else "NG",
    }


def run_dam():
    p = DAM
    H, b, nu, nd, L, N = p["H"], p["b"], p["n_up"], p["n_dn"], p["L"], p["n_strips"]
    B = nu * H + b + nd * H
    Hw = H + p["h_over"]

    doc = App.newDocument("CheckDam")
    # x 往下游、y 沿壩軸、z 往上。上游面插入中間點，讓每一條成為獨立的面
    up_pts = [App.Vector(nu * H * k / N * M, 0, H * k / N * M) for k in range(N, -1, -1)]
    poly = [App.Vector(0, 0, 0), App.Vector(B * M, 0, 0),
            App.Vector((B - nd * H) * M, 0, H * M)] + up_pts
    wire = Part.makePolygon(poly)        # 最後一點就是原點，多邊形會閉合
    solid = Part.Face(wire).extrude(App.Vector(0, L * M, 0))
    body = doc.addObject("Part::Feature", "Dam")
    body.Shape = solid
    doc.recompute()
    shp = body.Shape

    analysis, solver, mesh = new_analysis(doc, body)

    base = faces_where(shp, lambda f, n, c: n.z < -0.99)
    add_fixed(doc, analysis, body, base, "FixedBase")

    tol = 1.0  # mm
    upstream = faces_where(shp, lambda f, n, c: n.x < -0.1 and abs(c.x - nu * c.z) < tol)
    for fname in upstream:
        zc = shp.getElement(fname).CenterOfMass.z / M
        pw = GAMMA_W * (Hw - zc)
        ps = p["Ce"] * p["gamma_sub"] * max(p["H_sed"] - zc, 0.0)
        add_pressure(doc, analysis, body, [fname], pw + ps, "Pup_z{:.2f}".format(zc))

    if p["h_over"] > 0:
        crest = faces_where(shp, lambda f, n, c: n.z > 0.99)
        add_pressure(doc, analysis, body, crest, GAMMA_W * p["h_over"], "P_overflow")

    if p["impact_kN"] > 0:
        top_strip = max(upstream, key=lambda fn: shp.getElement(fn).CenterOfMass.z)
        # 方向取底面一條 x 向的邊（壩踵到壩趾），指向下游
        x_edge = [i for i, e in enumerate(shp.Edges)
                  if abs(e.Vertexes[0].Z) < tol and abs(e.Vertexes[1].Z) < tol
                  and abs(e.Vertexes[0].Y - e.Vertexes[1].Y) < tol]
        add_force(doc, analysis, body, [top_strip], p["impact_kN"],
                  (body, ["Edge{}".format(x_edge[0] + 1)]), "Impact")

    doc.recompute()
    stab = dam_stability(p)
    res = mesh_and_solve(doc, analysis, solver, mesh)
    return summarize(doc, res, {"structure": "防砂壩", "stability_per_m": stab})


# =============================================================
# 拱型預鑄固床工
# =============================================================
def run_groundsill():
    p = GS
    W, L, T = p["W"], p["L"], p["T"]
    s, r = p["arch_span"], p["arch_rise"]

    doc = App.newDocument("ArchGroundsill")
    # x 順流、y 橫流、z 往上；拱開口沿 y 方向，水可以從拱下穿過
    block = Part.makeBox(W * M, L * M, T * M)
    # 拱：沿 x 方向的圓柱，再把 z 向縮放成半橢圓（拱跨 s、拱高 r）
    cyl = Part.makeCylinder(s / 2 * M, W * M + 2, App.Vector(-1, L / 2 * M, 0),
                            App.Vector(1, 0, 0))
    mtx = App.Matrix()
    mtx.scale(1.0, 1.0, r / (s / 2.0))
    arch = cyl.transformGeometry(mtx)
    solid = block.cut(arch)

    if p["hole_d"] > 0:
        for i in range(p["hole_nx"]):
            for j in range(p["hole_ny"]):
                x = W * (i + 1) / (p["hole_nx"] + 1)
                y = L * (j + 1) / (p["hole_ny"] + 1)
                # 避開拱頂：孔位在拱跨內時，只從塊頂開到拱頂上方
                z0 = r if abs(y - L / 2) < s / 2 else 0.0
                cyl = Part.makeCylinder(p["hole_d"] / 2 * M, (T - z0) * M + 1,
                                        App.Vector(x * M, y * M, z0 * M))
                solid = solid.cut(cyl)
    solid = solid.removeSplitter()

    body = doc.addObject("Part::Feature", "Groundsill")
    body.Shape = solid
    doc.recompute()
    shp = body.Shape
    analysis, solver, mesh = new_analysis(doc, body)

    tol = 1.0
    # 只固定兩側拱腳底面；拱下方視為過水空間，不提供支承
    bottom = faces_where(shp, lambda f, n, c: n.z < -0.99 and abs(c.z) < tol)
    add_fixed(doc, analysis, body, bottom, "FixedFeet")

    # 上游面（x=0）：靜水壓取面中心深度，加上動水壓 0.5*rho*Cd*V^2
    upstream = faces_where(shp, lambda f, n, c: n.x < -0.99 and abs(c.x) < tol)
    p_hydro = GAMMA_W * (p["h"] + T / 2.0)
    p_dyn = 0.5 * 1.0 * p["Cd"] * p["V"] ** 2      # kPa（rho = 1.0 t/m3）
    add_pressure(doc, analysis, body, upstream, p_hydro + p_dyn, "P_upstream")
    # 下游面靜水壓（假設下游水深相同，抵消部分靜水壓）
    downstream = faces_where(shp, lambda f, n, c: n.x > 0.99 and abs(c.x - W * M) < tol)
    add_pressure(doc, analysis, body, downstream, p_hydro, "P_downstream")
    # 塊頂水重
    top = faces_where(shp, lambda f, n, c: n.z > 0.99 and abs(c.z - T * M) < tol)
    add_pressure(doc, analysis, body, top, GAMMA_W * p["h"], "P_top")

    if p["impact_kN"] > 0:
        x_edge = [i for i, e in enumerate(shp.Edges)
                  if e.Curve.__class__.__name__ == "Line"
                  and abs(e.Vertexes[0].Y - e.Vertexes[1].Y) < tol
                  and abs(e.Vertexes[0].Z - e.Vertexes[1].Z) < tol
                  and abs(e.Vertexes[0].X - e.Vertexes[1].X) > tol]
        add_force(doc, analysis, body, upstream, p["impact_kN"],
                  (body, ["Edge{}".format(x_edge[0] + 1)]), "Impact")

    doc.recompute()
    extra = {
        "structure": "拱型預鑄固床工",
        "p_upstream_kPa": round(p_hydro + p_dyn, 2),
        "p_dynamic_kPa": round(p_dyn, 2),
        "volume_m3": round(shp.Volume / M ** 3, 3),
        "porosity_ratio": round(1 - shp.Volume / (W * L * T * M ** 3), 3),
    }
    res = mesh_and_solve(doc, analysis, solver, mesh)
    return summarize(doc, res, extra)


# =============================================================
os.makedirs(OUT_DIR, exist_ok=True)
if STRUCTURE == "dam":
    RESULT = run_dam()
elif STRUCTURE == "groundsill":
    RESULT = run_groundsill()
else:
    raise ValueError("STRUCTURE 只能是 'dam' 或 'groundsill'")
