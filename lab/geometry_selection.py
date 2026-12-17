"""Research-only choice of intrinsics. A blind estimate never drives pose."""
from dataclasses import dataclass
import numpy as np

from geometry_benchmark import camera
from geometry_calibration import parameters


@dataclass(frozen=True)
class Selection:
    k: np.ndarray
    d: np.ndarray | None
    source: str
    guidance: str


def select(size,index,profile=None,focal_percent=80,assessment=None):
    if profile is not None:
        k,d = parameters(profile,index,size)
        return Selection(k,d,'calibrated','使用已核对的标定内参')
    if not 35 <= focal_percent <= 180:
        raise ValueError('假设焦距超出范围')
    if tuple(size) != (640,480):
        hint = '当前分辨率没有焦距筛选依据，请标定'
    elif assessment is None:
        hint = '尚无个人观测，使用假设焦距'
    elif assessment.passed:
        hint = '联合估计仅供对照，继续使用假设焦距'
    elif assessment.focal is None or any('子集失败' in s or '视角' in s for s in assessment.reasons):
        hint = '请补充清晰的左右和上下视角，暂用假设焦距'
    else:
        hint = '联合估计不稳定，建议标定，暂用假设焦距'
    return Selection(camera(*size,focal_percent/100),None,'assumed',hint)
