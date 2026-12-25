from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPainterPath, QPen, QRadialGradient

from .cat_rig import Pose


def draw_spidyy(
    p: QPainter,
    pose: Pose,
    base: QPointF,
    k: float,
    geo: dict | None = None,
) -> tuple[QPointF, QPointF]:
    """Draw an expressive 60 FPS chibi Spider-Man ('Spidyy') using CatWidget's Pose."""
    p.save()
    p.setRenderHint(QPainter.Antialiasing)

    bx = base.x() + pose.stand * 0.1 * k
    by = base.y()
    sq = max(-0.35, min(0.45, pose.squash))
    sx = 1.0 + sq * 0.18
    sy = 1.0 - sq * 0.16

    # Ground shadow + subtle crimson/cyan hero aura
    aura_r = 42.0 * k
    aura = QRadialGradient(QPointF(bx, by - 4 * k), aura_r)
    is_scan = bool(getattr(pose, "scanning", False) or getattr(pose, "thinking", False) or getattr(pose, "glasses", 0.0) > 0.5)
    aura_col = QColor(56, 189, 248, 80) if is_scan else QColor(239, 68, 68, 72)
    aura.setColorAt(0.0, aura_col)
    aura.setColorAt(0.65, QColor(aura_col.red(), aura_col.green(), aura_col.blue(), 22))
    aura.setColorAt(1.0, QColor(0, 0, 0, 0))
    p.setBrush(aura)
    p.setPen(Qt.PenStyle.NoPen)
    p.save()
    p.translate(bx, by - 4 * k)
    p.scale(1.0, 0.30)
    p.drawEllipse(QPointF(0, 0), aura_r, aura_r)
    p.restore()

    p.translate(bx, by)
    p.scale(sx, sy)
    p.rotate(max(-16.0, min(16.0, pose.lean * 0.55)))

    # --- Chibi Legs & Red Boots ---
    walk = math.sin(pose.gait) * 4.5 * k * min(1.0, abs(pose.gait) + 0.2) if pose.stand > 0.1 else 0.0
    for side, ox in ((-1, -12.0 * k), (1, 12.0 * k)):
        ly = -10.0 * k + (walk * side * 0.5)
        # Navy upper leg
        p.setBrush(QColor("#1e2952"))
        p.setPen(QPen(QColor("#0f172a"), 1.6 * k))
        p.drawRoundedRect(QRectF(ox - 7.5 * k, ly - 16 * k, 15 * k, 18 * k), 6 * k, 6 * k)
        # Crimson boot
        boot_g = QLinearGradient(ox - 8 * k, ly - 2 * k, ox + 8 * k, ly + 8 * k)
        boot_g.setColorAt(0.0, QColor("#ef4444"))
        boot_g.setColorAt(1.0, QColor("#991b1b"))
        p.setBrush(boot_g)
        p.drawRoundedRect(QRectF(ox - 8.5 * k, ly - 2 * k, 17 * k, 11 * k), 5.5 * k, 5.5 * k)

    # --- Torso (Navy sides + Crimson chest panel & Spider emblem) ---
    torso_y = -46.0 * k
    torso_rect = QRectF(-22.0 * k, torso_y, 44.0 * k, 36.0 * k)
    navy_g = QRadialGradient(QPointF(-4 * k, torso_y + 10 * k), 30 * k)
    navy_g.setColorAt(0.0, QColor("#243b6b"))
    navy_g.setColorAt(1.0, QColor("#111b36"))
    p.setBrush(navy_g)
    p.setPen(QPen(QColor("#0f172a"), 1.8 * k))
    p.drawRoundedRect(torso_rect, 15 * k, 15 * k)

    # Crimson chest diamond/panel
    chest_g = QLinearGradient(0, torso_y, 0, torso_y + 28 * k)
    chest_g.setColorAt(0.0, QColor("#f87171"))
    chest_g.setColorAt(0.35, QColor("#dc2626"))
    chest_g.setColorAt(1.0, QColor("#991b1b"))
    p.setBrush(chest_g)
    p.setPen(QPen(QColor("#7f1d1d"), 1.2 * k))
    chest = QPainterPath()
    chest.moveTo(-13 * k, torso_y + 2 * k)
    chest.lineTo(13 * k, torso_y + 2 * k)
    chest.lineTo(9 * k, torso_y + 26 * k)
    chest.lineTo(-9 * k, torso_y + 26 * k)
    chest.closeSubpath()
    p.drawPath(chest)

    # Crimson belt
    p.drawRoundedRect(QRectF(-21 * k, torso_y + 24 * k, 42 * k, 6 * k), 3 * k, 3 * k)

    # Mini black spider emblem on chest
    p.setBrush(QColor("#0f172a"))
    p.setPen(QPen(QColor("#0f172a"), 1.3 * k, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    sy_c = torso_y + 14 * k
    p.drawEllipse(QPointF(0, sy_c), 2.8 * k, 3.6 * k)
    for lx, ly in [(-6, -4), (-7, 0), (-6, 4), (6, -4), (7, 0), (6, 4)]:
        p.drawLine(QPointF(0, sy_c), QPointF(lx * k, sy_c + ly * k))

    # --- Arms (with subtle wave / paw lift) ---
    paw_lift = getattr(pose, "paw", 0.0) * 14.0 * k
    for side in (-1, 1):
        ax = side * 24.0 * k
        ay = torso_y + 8.0 * k - (paw_lift if side == 1 else 0.0)
        p.save()
        p.translate(ax, ay)
        p.rotate(side * (16.0 - getattr(pose, "paw", 0.0) * 45.0 if side == 1 else 16.0))
        arm_g = QLinearGradient(0, 0, 0, 22 * k)
        arm_g.setColorAt(0.0, QColor("#1e2952"))
        arm_g.setColorAt(0.45, QColor("#dc2626"))
        arm_g.setColorAt(1.0, QColor("#991b1b"))
        p.setBrush(arm_g)
        p.setPen(QPen(QColor("#0f172a"), 1.6 * k))
        p.drawRoundedRect(QRectF(-6 * k, 0, 12 * k, 22 * k), 6 * k, 6 * k)
        p.restore()

    # --- Chibi Spider-Man Head ---
    sleep_k = max(0.0, min(1.0, getattr(pose, "sleep", 0.0)))
    breath = math.sin(getattr(pose, "breath", 0.0)) * (2.2 if sleep_k > 0.3 else 0.8) * k
    head_cx = (pose.yaw + pose.head_yaw) * 0.14 * k
    head_cy = -76.0 * k + pose.pitch * 0.15 * k + sleep_k * 6.5 * k + breath * 0.6
    hrx = 34.0 * k
    hry = 31.0 * k

    p.save()
    p.translate(head_cx, head_cy)
    p.rotate((pose.head_yaw + pose.yaw) * 0.18 + sleep_k * 7.0)

    head_g = QRadialGradient(QPointF(-8 * k, -10 * k), hrx * 1.35)
    head_g.setColorAt(0.0, QColor("#f87171"))
    head_g.setColorAt(0.45, QColor("#dc2626"))
    head_g.setColorAt(1.0, QColor("#7f1d1d"))
    p.setBrush(head_g)
    p.setPen(QPen(QColor("#111317"), 2.0 * k))
    p.drawEllipse(QPointF(0, 0), hrx, hry)

    # Subtle mask web lines radiating from nose bridge
    web_pen = QPen(QColor(24, 10, 12, 115), 1.15 * k)
    p.setPen(web_pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    bridge = QPointF(pose.look_x * 2.5 * k, 2.0 * k)
    for ang_deg in (-145, -110, -70, -35, 25, 155):
        rad = math.radians(ang_deg)
        p.drawLine(bridge, QPointF(math.cos(rad) * hrx * 0.94, math.sin(rad) * hry * 0.94))
    p.drawArc(QRectF(-hrx * 0.55, -hry * 0.52, hrx * 1.1, hry * 1.04), 25 * 16, 130 * 16)
    p.drawArc(QRectF(-hrx * 0.82, -hry * 0.78, hrx * 1.64, hry * 1.56), 20 * 16, 140 * 16)

    # --- Expressive Spider-Man White Lenses (track cursor, blink, squint, happy) ---
    gx = pose.look_x * 3.2 * k
    gy = pose.look_y * 2.2 * k
    blink = max(0.08, min(1.15, pose.eye_scale))
    is_sleep = getattr(pose, "sleep", 0.0) > 0.5
    is_happy = getattr(pose, "happy", 0.0) > 0.45

    for side in (-1, 1):
        ex = side * 14.5 * k + gx
        ey = -2.0 * k + gy
        p.save()
        p.translate(ex, ey)
        p.rotate(side * -18.0)

        if is_sleep or blink < 0.22:
            # Closed / sleeping curved lens line
            p.setPen(QPen(QColor("#0f172a"), 2.4 * k, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawArc(QRectF(-10 * k, -4 * k, 20 * k, 10 * k), 190 * 16, 160 * 16)
        elif is_happy:
            # Happy '^ ^' spider lens
            p.setPen(QPen(QColor("#ffffff"), 2.8 * k, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawArc(QRectF(-9 * k, -4 * k, 18 * k, 12 * k), 20 * 16, 140 * 16)
        else:
            # Iconic black-rimmed expressive white Spider-Man eye lens
            lens_h = 12.5 * k * blink
            lens_w = 13.5 * k
            lens = QPainterPath()
            lens.moveTo(-lens_w * 0.85, 0)
            lens.cubicTo(-lens_w * 0.45, -lens_h, lens_w * 0.65, -lens_h * 0.95, lens_w * 0.9, -lens_h * 0.15)
            lens.cubicTo(lens_w * 0.55, lens_h * 0.82, -lens_w * 0.4, lens_h * 0.78, -lens_w * 0.85, 0)
            lens.closeSubpath()

            p.setBrush(QColor("#e0f2fe") if is_scan else QColor("#ffffff"))
            p.setPen(QPen(QColor("#090b0f"), 3.2 * k, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            p.drawPath(lens)

            # Visible expressive iris + pupil + catchlight tracking mouse cursor
            px = pose.look_x * 4.2 * k
            py = pose.look_y * 2.8 * k
            iris_col = QColor("#0284c7") if is_scan else QColor("#1e293b")
            p.setBrush(iris_col)
            p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(QPointF(px, py), 4.6 * k, 4.8 * k)

            p.setBrush(QColor("#090b0f"))
            p.drawEllipse(QPointF(px, py), 2.7 * k, 2.9 * k)

            p.setBrush(QColor("#ffffff"))
            p.drawEllipse(QPointF(px - 1.3 * k, py - 1.4 * k), 1.35 * k, 1.35 * k)

        p.restore()

    p.restore()

    # --- Spiderweb Cocoon ('jhale me band') when sleeping / napping ---
    if sleep_k > 0.15:
        p.save()
        p.translate(bx, by - 46 * k)
        cocoon_alpha = int(230 * sleep_k)
        # Translucent silk wrap visible on both light and dark backgrounds
        silk_g = QRadialGradient(QPointF(0, 0), 44 * k)
        silk_g.setColorAt(0.0, QColor(226, 232, 240, int(95 * sleep_k)))
        silk_g.setColorAt(0.7, QColor(148, 163, 184, int(135 * sleep_k)))
        silk_g.setColorAt(1.0, QColor(100, 116, 139, 0))
        p.setBrush(silk_g)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(QPointF(0, 2 * k), 35 * k, 47 * k)

        # Dark-rimmed silk web spokes + concentric rings so it stands out on white screens too
        for pen_col, pen_w in [
            (QColor(30, 41, 59, int(170 * sleep_k)), 2.2 * k),
            (QColor(248, 250, 252, cocoon_alpha), 1.2 * k),
        ]:
            p.setPen(QPen(pen_col, pen_w))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawLine(QPointF(0, -44 * k), QPointF(0, -82 * k))
            for deg in range(0, 360, 36):
                rad = math.radians(deg)
                p.drawLine(QPointF(0, 0), QPointF(math.cos(rad) * 33 * k, math.sin(rad) * 45 * k))
            for ring_r in (0.35, 0.62, 0.88):
                p.drawEllipse(QPointF(0, 0), 33 * k * ring_r, 44 * k * ring_r)
        p.restore()

    # --- Gentle falling winter snow / web-fluff particles around Spidyy ---
    b_ph = getattr(pose, "breath", 0.0)
    p.save()
    p.setPen(Qt.PenStyle.NoPen)
    for i in range(18):
        speed = 0.28 + (i % 5) * 0.07
        prog = ((b_ph * speed + i * 0.19) % 1.0)
        fx = bx + (math.sin(i * 2.3 + b_ph * 0.6) * 48.0 + ((i * 29) % 90 - 45) * 0.55) * k
        fy = by - 118.0 * k + prog * 124.0 * k
        fade = math.sin(prog * math.pi)
        alpha = int((225 if sleep_k > 0.3 else 195) * fade)
        r = (1.6 + (i % 3) * 0.8) * k
        # Subtle slate rim so snowflakes are clearly visible even on pure white backgrounds
        p.setBrush(QColor(51, 65, 85, int(alpha * 0.55)))
        p.drawEllipse(QPointF(fx, fy), r + 0.9 * k, r + 0.9 * k)
        p.setBrush(QColor(224, 242, 254, alpha))
        p.drawEllipse(QPointF(fx, fy), r, r)
    p.restore()

    # Floating 'z Z' sleep glyphs when napping
    if sleep_k > 0.45:
        p.save()
        f = p.font()
        f.setBold(True)
        for idx, (ox, oy, sz) in enumerate([(18, -108, 9), (27, -122, 12)]):
            drift = math.sin(b_ph * 0.9 + idx * 1.4) * 3.0 * k
            alpha = int(200 * sleep_k)
            f.setPointSizeF(max(7.0, sz * k))
            p.setFont(f)
            p.setPen(QColor(226, 232, 240, alpha))
            p.drawText(QPointF(head_cx + ox * k, by + oy * k + drift), "z" if idx == 0 else "Z")
        p.restore()

    p.restore()

    paws = QPointF(bx, by)
    top = QPointF(bx + head_cx, by + head_cy - hry - 6 * k)
    return paws, top
