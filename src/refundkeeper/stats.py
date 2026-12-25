"""소표본 비율의 Wilson 신뢰구간. 평가 지표(M5)와 측정 보고에서 건수와 함께 출력한다."""
from math import sqrt

Z_95 = 1.959963984540054


def wilson_interval(successes: int, n: int, z: float = Z_95) -> tuple[float, float]:
    """이항 비율의 Wilson score 구간(기본 95%). n=0 이면 정보가 없으므로 (0, 1)."""
    if n < 0 or not 0 <= successes <= n:
        raise ValueError(f"잘못된 표본: {successes}/{n}")
    if n == 0:
        return 0.0, 1.0
    p = successes / n
    denom = 1 + z * z / n
    center = (p + z * z / (2 * n)) / denom
    half = z * sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    lo = 0.0 if successes == 0 else max(0.0, center - half)    # 경계는 수학적으로 정확히 0/1 (부동소수점 오차 방지)
    hi = 1.0 if successes == n else min(1.0, center + half)
    return lo, hi


def format_rate(successes: int, n: int, z: float = Z_95) -> str:
    """'29/31 = 93.5% (Wilson 95% CI 79.3%~98.2%)' 형식. 표본 수가 항상 함께 나온다."""
    if n == 0:
        return "0/0 = n/a (표본 없음)"
    lo, hi = wilson_interval(successes, n, z)
    return f"{successes}/{n} = {successes / n:.1%} (Wilson 95% CI {lo:.1%}~{hi:.1%})"
