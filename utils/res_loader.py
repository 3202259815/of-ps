import os
import json
import logging
from PIL import Image

logger = logging.getLogger(__name__)

res = {}
data_dir = "./resources/data"
img_dir = "./resources/swirlnoisetexture"


def table_rows(resource_name, table_name):
    """返回资源表行；表缺失、空表或容器类型错误时返回空序列。"""
    resource = res.get(resource_name)
    if not isinstance(resource, dict):
        return ()
    table = resource.get(table_name)
    if not isinstance(table, dict):
        return ()
    rows = table.get("datas")
    if not isinstance(rows, (list, tuple)):
        return ()
    return rows


def find_row(resource_name, table_name, row_id):
    """按真实 i_d 查行；损坏的数字字符串由 int 向上传播。"""
    for row in table_rows(resource_name, table_name):
        if not isinstance(row, dict):
            continue
        value = row.get("i_d")
        if not isinstance(value, (int, str)):
            continue
        if int(value) == row_id:
            return row
    return None


def convert_lists_to_tuples(obj):
    if isinstance(obj, list):
        return tuple(convert_lists_to_tuples(item) for item in obj)
    elif isinstance(obj, dict):
        return {key: convert_lists_to_tuples(value) for key, value in obj.items()}
    else:
        return obj


IMG_EXTS = (".png", ".jpg", ".jpeg", ".webp")


def init():
    global res
    if not os.path.isdir(data_dir):
        raise FileNotFoundError(
            "缺少配置表目录 %s（部署时必须把 resources/data 挂载或复制进去）" % data_dir
        )
    for f in os.listdir(data_dir):
        if not f.lower().endswith(".json"):
            continue
        with open(os.path.join(data_dir, f), "r", encoding="UTF-8") as jf:
            res[f.split(".")[0]] = json.load(jf)
    # 染色用的 swirl 噪声贴图：缺失时只告警，不让整个服务端起不来（染色旋涡会退化）
    if os.path.isdir(img_dir):
        for f in os.listdir(img_dir):
            if not f.lower().endswith(IMG_EXTS):
                continue
            try:
                res[f] = Image.open(os.path.join(img_dir, f)).convert("RGBA")
            except Exception:          # noqa: BLE001
                logger.warning("swirl 贴图读取失败，已跳过：%s", f, exc_info=True)
    else:
        logger.warning("缺少 swirl 贴图目录 %s，染色旋涡将不可用（不影响启动）", img_dir)
    for key in res:
        res[key] = convert_lists_to_tuples(res[key])
