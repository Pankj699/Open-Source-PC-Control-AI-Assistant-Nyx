"""Shared month-driven seasonal effects engine for Jadoo (CatWidget & Hud).

Seasons by month (override with JADOO_SEASON env var):
    12, 1, 2 -> winter   (drifting snow & 3D snow drifts)
    3, 4     -> spring   (sakura/blush petals & blossom bank)
    5, 6     -> summer   (golden/lime-gold fireflies & sun-rim shimmer)
    7, 8, 9  -> monsoon  (slanted rain, floor ripples, wet film & dripping beads)
    10, 11   -> autumn   (fluttering burnt-orange/gold/russet leaves)
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import math
import os
import random

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QRadialGradient,
)

VALID_SEASONS = ("winter", "spring", "summer", "monsoon", "autumn")

SEASON_SPEC: dict[str, dict] = {
    "winter": {
        "max_cat": 28,
        "max_hud": 18,
        "spawn_cat": (0.08, 0.18),
        "spawn_hud": (0.14, 0.24),
    },
    "spring": {
        "max_cat": 28,
        "max_hud": 18,
        "spawn_cat": (0.07, 0.16),
        "spawn_hud": (0.12, 0.22),
    },
    "summer": {
        "max_cat": 18,
        "max_hud": 14,
        "spawn_cat": (0.18, 0.34),
        "spawn_hud": (0.22, 0.38),
    },
    "monsoon": {
        "max_cat": 48,
        "max_hud": 28,
        "spawn_cat": (0.025, 0.055),
        "spawn_hud": (0.04, 0.08),
    },
    "autumn": {
        "max_cat": 28,
        "max_hud": 18,
        "spawn_cat": (0.08, 0.17),
        "spawn_hud": (0.13, 0.23),
    },
}

_SPRING_COLORS = (
    QColor(255, 198, 218),
    QColor(255, 174, 202),
    QColor(255, 236, 242),
)
_AUTUMN_COLORS = (
    QColor(232, 102, 34),
    QColor(238, 166, 38),
    QColor(178, 66, 30),
    QColor(214, 124, 34),
)


@dataclass
class SeasonParticle:
    x: float
    y: float
    vx: float
    vy: float
    size: float
    alpha: float
    phase: float
    rot: float = 0.0
    vrot: float = 0.0
    color_idx: int = 0
    kind: str = ""
    ripple_age: float = -1.0  # >=0 when monsoon drop hits floor and becomes splash ripple


def current_season() -> str:
    env = os.environ.get("JADOO_SEASON", "").strip().lower()
    if env in VALID_SEASONS:
        return env
    month = datetime.now().month
    if month in (12, 1, 2):
        return "winter"
    if month in (3, 4):
        return "spring"
    if month in (5, 6):
        return "summer"
    if month in (7, 8, 9):
        return "monsoon"
    return "autumn"


def spawn_particle(
    season: str,
    x_min: float,
    x_max: float,
    y_top: float,
    y_floor: float,
    k: float = 1.0,
    burst: bool = False,
) -> SeasonParticle:
    x = random.uniform(x_min, x_max)
    if season == "winter":
        return SeasonParticle(
            x=x,
            y=y_top,
            vx=random.uniform(-6.0, 6.0) * k,
            vy=random.uniform(22.0, 42.0) * k,
            size=random.uniform(1.3, 2.8) * k,
            alpha=random.uniform(0.55, 0.95),
            phase=random.uniform(0.0, math.tau),
            kind="snow",
        )
    if season == "spring":
        return SeasonParticle(
            x=x,
            y=y_top,
            vx=random.uniform(4.0, 14.0) * k * (1.5 if burst else 1.0),
            vy=random.uniform(20.0, 38.0) * k,
            size=random.uniform(2.6, 4.4) * k,
            alpha=random.uniform(0.68, 0.95),
            phase=random.uniform(0.0, math.tau),
            rot=random.uniform(0.0, math.tau),
            vrot=random.uniform(-2.6, 2.6),
            color_idx=random.randrange(len(_SPRING_COLORS)),
            kind="petal",
        )
    if season == "summer":
        y0 = random.uniform(max(y_top, y_floor - 115.0 * k), y_floor - 8.0 * k)
        return SeasonParticle(
            x=x,
            y=y0,
            vx=random.uniform(-10.0, 10.0) * k,
            vy=random.uniform(-16.0, -7.0) * k,
            size=random.uniform(2.0, 3.6) * k,
            alpha=random.uniform(0.55, 0.95),
            phase=random.uniform(0.0, math.tau),
            color_idx=random.randint(0, 1),
            kind="firefly",
        )
    if season == "monsoon":
        return SeasonParticle(
            x=x,
            y=y_top,
            vx=random.uniform(-42.0, -24.0) * k,
            vy=random.uniform(210.0, 310.0) * k,
            size=random.uniform(7.5, 13.5) * k,
            alpha=random.uniform(0.42, 0.78),
            phase=random.uniform(0.0, math.tau),
            kind="rain",
        )
    # autumn
    return SeasonParticle(
        x=x,
        y=y_top,
        vx=random.uniform(-12.0, 14.0) * k * (1.4 if burst else 1.0),
        vy=random.uniform(26.0, 48.0) * k,
        size=random.uniform(3.2, 5.2) * k,
        alpha=random.uniform(0.72, 0.96),
        phase=random.uniform(0.0, math.tau),
        rot=random.uniform(0.0, math.tau),
        vrot=random.uniform(-3.2, 3.2),
        color_idx=random.randrange(len(_AUTUMN_COLORS)),
        kind="leaf",
    )


def step_particles(
    particles: list[SeasonParticle],
    season: str,
    dt: float,
    t: float,
    floor_y: float,
    top_y: float = 0.0,
    cursor_pos: QPointF | None = None,
    k: float = 1.0,
    wanted: bool = True,
    alpha: float = 1.0,
    brush_pts: list[list[float]] | None = None,
) -> list[SeasonParticle]:
    alive: list[SeasonParticle] = []
    push_r = 28.0 * k
    for p in particles:
        if p.ripple_age >= 0.0:
            p.ripple_age += dt
            if p.ripple_age < 0.36 and (wanted or alpha > 0.02):
                alive.append(p)
            continue

        p.phase += dt * (2.6 if season == "autumn" else 2.1)
        p.rot += p.vrot * dt

        if season == "summer":
            sway_x = math.sin(p.phase) * 14.0 * k * dt
            sway_y = math.cos(p.phase * 0.7) * 5.0 * k * dt
            nx = p.x + p.vx * dt + sway_x
            ny = p.y + p.vy * dt + sway_y
            # Gently swirl fireflies around cursor
            if cursor_pos is not None:
                dx = nx - cursor_pos.x()
                dy = ny - cursor_pos.y()
                d = math.hypot(dx, dy)
                if 1.0 < d < 42.0 * k:
                    tx, ty = -dy / d, dx / d
                    swirl = (1.0 - d / (42.0 * k)) * 45.0 * k * dt
                    nx += tx * swirl + (dx / d) * 10.0 * k * dt
                    ny += ty * swirl
            if ny >= top_y - 12.0 * k and ny <= floor_y and (wanted or alpha > 0.02):
                p.x, p.y = nx, ny
                alive.append(p)
            continue

        if season == "monsoon":
            nx = p.x + p.vx * dt
            ny = p.y + p.vy * dt
            # Small umbrella effect around cursor
            if cursor_pos is not None:
                dx = nx - cursor_pos.x()
                dy = ny - cursor_pos.y()
                d = math.hypot(dx, dy)
                if 0.5 < d < 26.0 * k:
                    push = (1.0 - d / (26.0 * k)) * 120.0 * k * dt
                    nx += (dx / d) * push
            if ny >= floor_y:
                if wanted or alpha > 0.05:
                    p.x = nx
                    p.y = floor_y
                    p.ripple_age = 0.0
                    alive.append(p)
                continue
            if wanted or alpha > 0.02:
                p.x, p.y = nx, ny
                alive.append(p)
            continue

        # winter / spring / autumn
        sway_amp = 22.0 if season == "autumn" else (18.0 if season == "spring" else 14.0)
        sway = math.sin(p.phase) * sway_amp * k * dt
        nx = p.x + p.vx * dt + sway
        ny = p.y + p.vy * dt
        if cursor_pos is not None:
            dx = nx - cursor_pos.x()
            dy = ny - cursor_pos.y()
            d = math.hypot(dx, dy)
            if 0.5 < d < push_r:
                push = (1.0 - d / push_r) * 85.0 * k * dt
                nx += (dx / d) * push
                ny += (dy / d) * push * 0.35
        elif brush_pts:
            for bx, by, bs in brush_pts:
                dx, dy = nx - bx, ny - by
                if dx * dx + dy * dy < (push_r * push_r) and bs > 0.12:
                    nx += (1.0 if dx >= 0 else -1.0) * 32.0 * k * dt * bs
                    break

        if ny < floor_y and (wanted or alpha > 0.02):
            p.x, p.y = nx, ny
            alive.append(p)
    return alive


def paint_particles(
    p: QPainter,
    particles: list[SeasonParticle],
    season: str,
    alpha: float = 1.0,
    floor_y: float | None = None,
    k: float = 1.0,
) -> None:
    if not particles or alpha <= 0.01:
        return
    p.save()
    p.setRenderHint(QPainter.Antialiasing, True)
    for f in particles:
        if f.ripple_age >= 0.0:
            # Monsoon floor splash ripple
            u = min(1.0, f.ripple_age / 0.36)
            ra = int(165 * (1.0 - u) * alpha)
            if ra <= 2:
                continue
            rx = (2.5 + 8.5 * u) * k
            ry = rx * 0.35
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(QColor(190, 226, 255, ra), max(0.8, 1.0 * k)))
            p.drawEllipse(QPointF(f.x, f.y), rx, ry)
            continue

        dist_fade = 1.0
        if floor_y is not None and season != "summer":
            dist_fade = max(0.0, min(1.0, (floor_y - f.y) / (24.0 * k)))
        a = int(245 * f.alpha * alpha * dist_fade)
        if a <= 3:
            continue

        if season == "winter":
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(51, 65, 85, int(a * 0.42)))
            p.drawEllipse(QPointF(f.x, f.y), f.size + 0.65 * k, f.size + 0.65 * k)
            p.setBrush(QColor(242, 249, 255, a))
            p.drawEllipse(QPointF(f.x, f.y), f.size, f.size)

        elif season == "spring":
            col = QColor(_SPRING_COLORS[f.color_idx % len(_SPRING_COLORS)])
            col.setAlpha(a)
            p.save()
            p.translate(f.x, f.y)
            p.rotate(math.degrees(f.rot))
            p.setPen(QPen(QColor(224, 130, 165, int(a * 0.45)), max(0.5, 0.55 * k)))
            p.setBrush(col)
            r = f.size
            petal = QPainterPath()
            petal.moveTo(0, -r)
            petal.cubicTo(r * 0.85, -r * 0.6, r * 0.9, r * 0.4, 0, r)
            petal.cubicTo(-r * 0.9, r * 0.4, -r * 0.85, -r * 0.6, 0, -r)
            p.drawPath(petal)
            p.restore()

        elif season == "summer":
            pulse = 0.45 + 0.55 * (0.5 + 0.5 * math.sin(f.phase * 1.4))
            fa = int(a * pulse)
            if fa <= 3:
                continue
            rad = f.size * (2.6 + 0.6 * pulse)
            glow = QRadialGradient(QPointF(f.x, f.y), rad)
            if f.color_idx == 0:
                glow.setColorAt(0.0, QColor(255, 248, 170, fa))
                glow.setColorAt(0.45, QColor(250, 212, 70, int(fa * 0.55)))
                glow.setColorAt(1.0, QColor(250, 212, 70, 0))
            else:
                glow.setColorAt(0.0, QColor(235, 255, 165, fa))
                glow.setColorAt(0.45, QColor(186, 232, 65, int(fa * 0.55)))
                glow.setColorAt(1.0, QColor(186, 232, 65, 0))
            p.setPen(Qt.NoPen)
            p.setBrush(glow)
            p.drawEllipse(QPointF(f.x, f.y), rad, rad)

        elif season == "monsoon":
            dx = (f.vx / max(1.0, f.vy)) * f.size
            pen = QPen(QColor(188, 224, 255, a), max(0.9, 1.15 * k), Qt.SolidLine, Qt.RoundCap)
            p.setPen(pen)
            p.drawLine(QPointF(f.x, f.y), QPointF(f.x - dx, f.y - f.size))

        else:  # autumn
            col = QColor(_AUTUMN_COLORS[f.color_idx % len(_AUTUMN_COLORS)])
            col.setAlpha(a)
            p.save()
            p.translate(f.x, f.y)
            p.rotate(math.degrees(f.rot))
            p.setPen(QPen(QColor(92, 36, 14, int(a * 0.5)), max(0.6, 0.65 * k)))
            p.setBrush(col)
            r = f.size
            leaf = QPainterPath()
            leaf.moveTo(0, -r)
            leaf.quadTo(r * 0.95, -r * 0.15, 0, r)
            leaf.quadTo(-r * 0.95, -r * 0.15, 0, -r)
            p.drawPath(leaf)
            p.drawLine(QPointF(0, -r * 0.6), QPointF(0, r * 0.75))
            p.restore()
    p.restore()


def hover_melt(
    x: float,
    y: float,
    brush_pts: list[list[float]] | None = None,
    cursor_pos: QPointF | None = None,
    rad: float = 24.0,
) -> float:
    """Return 0..1 surface multiplier after subtracting cursor & decaying brush stamps."""
    atten = 1.0
    if cursor_pos is not None:
        d = math.hypot(x - cursor_pos.x(), y - cursor_pos.y())
        if d < rad:
            atten = min(atten, (d / rad) ** 1.7)
    if brush_pts:
        for bx, by, strength in brush_pts:
            d = math.hypot(x - bx, y - by)
            if d < rad:
                t = (d / rad) ** 1.5
                atten = min(atten, 1.0 - strength * (1.0 - t))
    return max(0.0, min(1.0, atten))


def newly_cleared(
    pts: list[tuple[float, float]],
    prev_stamps: list[list[float]],
    new_stamp: list[float] | None,
    rad: float = 24.0,
) -> list[tuple[float, float]]:
    """Return top-contour points freshly cleared during a swipe."""
    if new_stamp is None or not pts:
        return []
    after_stamps = [*prev_stamps, new_stamp]
    cleared: list[tuple[float, float]] = []
    for x, y in pts:
        before = hover_melt(x, y, prev_stamps, None, rad=rad)
        after = hover_melt(x, y, after_stamps, None, rad=rad)
        if before >= 0.35 and (before - after) >= 0.18:
            cleared.append((x, y))
    return cleared


def _build_bank_path(
    seg: list[tuple[float, float]],
    cov: float,
    base_thick: float,
    k: float,
    brush_pts: list[list[float]] | None,
    cursor_pos: QPointF | None,
    rad: float,
    bot_drop: float = 0.35,
    wave_amp: float = 0.25,
) -> tuple[QPainterPath | None, float, float]:
    n = len(seg)
    if n < 2:
        return None, 0.0, 0.0
    top_edge: list[QPointF] = []
    bot_edge: list[QPointF] = []
    min_y, max_y = 9999.0, -9999.0
    for i, (x, y) in enumerate(seg):
        u = i / max(1, n - 1)
        taper = math.sin(math.pi * u) ** 0.55
        wave = 1.0 + wave_amp * math.sin(u * 13.0 + x * 0.08) + (wave_amp * 0.55) * math.cos(u * 21.0)
        brush = hover_melt(x, y, brush_pts, cursor_pos, rad=rad)
        thick = max(0.0, base_thick * k * cov * taper * wave * brush)
        yt = y - thick * 0.72
        yb = y + thick * bot_drop + 0.6 * k * brush
        top_edge.append(QPointF(x, yt))
        bot_edge.append(QPointF(x, yb))
        min_y = min(min_y, yt)
        max_y = max(max_y, yb)

    if max_y - min_y < 0.6:
        return None, min_y, max_y

    path = QPainterPath()
    path.moveTo(top_edge[0])
    for i in range(1, n):
        prev, cur = top_edge[i - 1], top_edge[i]
        path.quadTo(prev, QPointF((prev.x() + cur.x()) * 0.5, (prev.y() + cur.y()) * 0.5))
    path.lineTo(top_edge[-1])
    for i in range(n - 1, 0, -1):
        cur, prev = bot_edge[i], bot_edge[i - 1]
        path.quadTo(cur, QPointF((cur.x() + prev.x()) * 0.5, (cur.y() + prev.y()) * 0.5))
    path.closeSubpath()
    return path, min_y, max_y


def _paint_side_overflow(
    p: QPainter,
    seg: list[tuple[float, float]],
    season: str,
    overflow: float,
    alpha: float,
    t: float,
    k: float,
) -> None:
    if overflow <= 0.02 or len(seg) < 4:
        return
    ends = (seg[0], seg[-1])
    for idx, (ex, ey) in enumerate(ends):
        side = -1.0 if idx == 0 else 1.0
        if season == "winter":
            r = (2.2 + 2.4 * overflow) * k
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(240, 246, 253, int(235 * alpha * overflow)))
            p.drawEllipse(QPointF(ex + side * 1.5 * k, ey + 2.5 * k * overflow), r, r * 0.85)
        elif season == "spring":
            for j in range(2):
                col = QColor(_SPRING_COLORS[(idx + j) % len(_SPRING_COLORS)])
                col.setAlpha(int(225 * alpha * overflow))
                p.save()
                p.translate(ex + side * (2.0 + j * 2.5) * k, ey + (3.0 + j * 4.5) * k * overflow)
                p.rotate(side * (25 + j * 22))
                p.setPen(Qt.NoPen)
                p.setBrush(col)
                p.drawEllipse(QPointF(0, 0), 2.8 * k, 1.8 * k)
                p.restore()
        elif season == "monsoon":
            # Curved wet trickle + gravity-accelerated teardrop bead with specular glint
            drop_u = (t * 0.85 + idx * 0.45) % 1.0
            drop_y = ey + (drop_u * drop_u) * 16.0 * k * overflow
            drop_x = ex + side * 1.5 * k
            p.setPen(QPen(QColor(175, 220, 255, int(135 * alpha * overflow)), 1.1 * k))
            p.drawLine(QPointF(ex, ey), QPointF(drop_x, drop_y))
            bead_a = int(210 * alpha * overflow * (1.0 - drop_u * 0.6))
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(188, 226, 255, bead_a))
            p.drawEllipse(QPointF(drop_x, drop_y), 1.8 * k, 2.5 * k)
            p.setBrush(QColor(255, 255, 255, int(bead_a * 0.9)))
            p.drawEllipse(QPointF(drop_x - 0.5 * k, drop_y - 0.7 * k), 0.6 * k, 0.7 * k)
        elif season == "autumn":
            for j in range(2):
                col = QColor(_AUTUMN_COLORS[(idx + j) % len(_AUTUMN_COLORS)])
                col.setAlpha(int(230 * alpha * overflow))
                p.save()
                p.translate(ex + side * (2.5 + j * 2.0) * k, ey + (3.5 + j * 5.0) * k * overflow)
                p.rotate(side * (35 + j * 25))
                p.setPen(Qt.NoPen)
                p.setBrush(col)
                p.drawEllipse(QPointF(0, 0), 3.3 * k, 2.1 * k)
                p.restore()


def paint_surface_effect(
    p: QPainter,
    segs: list[list[tuple[float, float]]],
    season: str,
    cover: float,
    alpha: float,
    t: float,
    brush_pts: list[list[float]] | None = None,
    cursor_pos: QPointF | None = None,
    k: float = 1.0,
    is_hud: bool = False,
) -> None:
    if not segs or cover <= 0.01 or alpha <= 0.01:
        return
    cov = max(0.0, min(1.0, cover * alpha))
    rad = (26.0 if is_hud else 22.0) * k
    overflow = max(0.0, (cover - 0.72) / 0.28) if cover > 0.72 else 0.0

    p.save()
    p.setRenderHint(QPainter.Antialiasing, True)
    p.setOpacity(max(0.0, min(1.0, alpha)))

    for seg in segs:
        if season == "winter":
            path, min_y, max_y = _build_bank_path(seg, cov, 6.0, k, brush_pts, cursor_pos, rad)
            if path is None:
                continue
            p.save()
            p.translate(0, 1.4 * k)
            p.setBrush(QColor(15, 23, 42, int(75 * cov)))
            p.setPen(Qt.NoPen)
            p.drawPath(path)
            p.restore()

            grad = QLinearGradient(QPointF(0, min_y), QPointF(0, max_y))
            grad.setColorAt(0.0, QColor("#ffffff"))
            grad.setColorAt(0.55, QColor("#f0f6fd"))
            grad.setColorAt(1.0, QColor("#cadaec"))
            p.setBrush(grad)
            p.setPen(QPen(QColor(148, 163, 184, 110), 0.7 * k))
            p.drawPath(path)

        elif season == "spring":
            path, min_y, max_y = _build_bank_path(seg, cov, 4.4, k, brush_pts, cursor_pos, rad, wave_amp=0.22)
            if path is not None:
                grad = QLinearGradient(QPointF(0, min_y), QPointF(0, max_y))
                grad.setColorAt(0.0, QColor(255, 224, 236, int(235 * cov)))
                grad.setColorAt(1.0, QColor(255, 182, 208, int(210 * cov)))
                p.setBrush(grad)
                p.setPen(Qt.NoPen)
                p.drawPath(path)
            # Individual overlapping petals along the crest
            step = max(1, len(seg) // 10)
            for i in range(0, len(seg), step):
                x, y = seg[i]
                att = hover_melt(x, y, brush_pts, cursor_pos, rad=rad)
                if att < 0.25:
                    continue
                col = QColor(_SPRING_COLORS[i % len(_SPRING_COLORS)])
                col.setAlpha(int(230 * cov * att))
                p.save()
                p.translate(x, y - 1.6 * k * cov * att)
                p.rotate((i * 37) % 180 - 90)
                p.setPen(Qt.NoPen)
                p.setBrush(col)
                p.drawEllipse(QPointF(0, 0), 3.0 * k * att, 1.9 * k * att)
                p.restore()

        elif season == "monsoon":
            # Thin (3.0px) translucent glossy water film + animated ripple + specular meniscus
            n = len(seg)
            film = QPainterPath()
            hi = QPainterPath()
            started = False
            for i, (x, y) in enumerate(seg):
                att = hover_melt(x, y, brush_pts, cursor_pos, rad=rad)
                ripple = 0.6 * math.sin(t * 5.0 + x * 0.16) * k * cov * att
                yt = y - (2.2 * k * cov * att) + ripple
                if not started:
                    film.moveTo(x, yt)
                    hi.moveTo(x, yt)
                    started = True
                else:
                    film.lineTo(x, yt)
                    hi.lineTo(x, yt)
            for x, y in reversed(seg):
                film.lineTo(x, y + 0.8 * k)
            film.closeSubpath()
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(150, 208, 255, int(115 * cov)))
            p.drawPath(film)
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(QColor(235, 248, 255, int(190 * cov)), max(0.9, 1.1 * k)))
            p.drawPath(hi)

        elif season == "autumn":
            # Two overlapping layers of crisp individual autumn leaves (no solid background blob)
            step = max(1, len(seg) // 12)
            for layer in (0, 1):
                for i in range(layer, len(seg), step):
                    x, y = seg[i]
                    att = hover_melt(x, y, brush_pts, cursor_pos, rad=rad)
                    if att < 0.25:
                        continue
                    col = QColor(_AUTUMN_COLORS[(i + layer) % len(_AUTUMN_COLORS)])
                    col.setAlpha(int(235 * cov * att))
                    p.save()
                    p.translate(x + (layer - 0.5) * 1.5 * k, y - (1.2 + layer * 1.6) * k * cov * att)
                    p.rotate(((i * 43 + layer * 55) % 140) - 70)
                    p.setPen(QPen(QColor(88, 32, 12, int(125 * cov * att)), 0.6 * k))
                    p.setBrush(col)
                    r = (3.4 - layer * 0.4) * k * att
                    leaf = QPainterPath()
                    leaf.moveTo(-r, 0)
                    leaf.quadTo(0, -r * 0.72, r, 0)
                    leaf.quadTo(0, r * 0.72, -r, 0)
                    p.drawPath(leaf)
                    p.restore()

        else:  # summer: warm golden sun-rim shimmer
            rim = QPainterPath()
            for i, (x, y) in enumerate(seg):
                shimmer = 0.5 * math.sin(t * 2.5 + x * 0.12) * k
                pt = QPointF(x, y - 1.0 * k + shimmer)
                if i == 0:
                    rim.moveTo(pt)
                else:
                    rim.lineTo(pt)
            glow_a = int((110 + 45 * math.sin(t * 2.0)) * cov)
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(QColor(255, 224, 110, glow_a), 2.4 * k, Qt.SolidLine, Qt.RoundCap))
            p.drawPath(rim)

        if overflow > 0.02:
            _paint_side_overflow(p, seg, season, overflow, alpha, t, k)

    p.restore()
