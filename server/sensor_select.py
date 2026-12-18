# -*- coding: utf-8 -*-
"""传感器源选择（纯数据，不导入 psutil / .NET / LHM）。

StatusCollector、提权传感器助手和主进程的 StatusClient 共用这里的规则，
避免主进程为了按用户设置挑选温度/风扇源而加载重型依赖。
"""


def pick_temp(sources, sel):
    """按用户选择挑温度源。auto 优先级: CPU Package > Core Max > ACPI >
    GPU 核心 > GPU 热点 > 任意有值。"""
    have = [s for s in (sources or []) if s.get("value") is not None]
    if sel != "auto":
        for s in have:
            if s.get("id") == sel:
                return {"id": s["id"], "name": s["name"],
                        "value": round(float(s["value"]), 1)}
        return None
    if not have:
        return None

    def find(*keys):
        for s in have:
            low = f"{s.get('name', '')} {s.get('kind', '')}".lower()
            if any(k in low for k in keys):
                return s
        return None

    for keys in (("cpu package",), ("core max", "core average", "cpu"),
                 ("acpi",), ("gpu core",), ("hot spot", "hotspot"),
                 ("core #1", "core#1")):
        s = find(*keys)
        if s:
            break
    else:
        s = have[0]
    return {"id": s["id"], "name": s["name"],
            "value": round(float(s["value"]), 1)}


def _fan_rpm(source):
    """兼容内部源的 rpm 字段和 /api/sensors 返回的 value 字段。"""
    if not isinstance(source, dict):
        return None
    if "rpm" in source:
        return source.get("rpm")
    return source.get("value")


def pick_fans(sources, sel):
    if sel == "auto":
        return [{"name": s.get("name") or s.get("id") or "",
                 "rpm": int(round(float(_fan_rpm(s))))}
                for s in (sources or [])
                if _fan_rpm(s) is not None]
    for s in (sources or []):
        if s.get("id") == sel:
            rpm = _fan_rpm(s)
            if rpm is None:
                return [{"name": s.get("name") or s.get("id") or "", "rpm": None}]
            return [{"name": s.get("name") or s.get("id") or "",
                     "rpm": int(round(float(rpm)))}]
    return []
