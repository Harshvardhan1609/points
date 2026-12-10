"""Styled metric card components for ClassXP."""

from __future__ import annotations

import html
from typing import Sequence

import streamlit as st

_VALID_TONES = {"indigo", "emerald", "sky", "amber", "rose"}


def metric_card(
    label: str,
    value: str | int,
    *,
    subtitle: str = "",
    icon: str = "📊",
    tone: str = "indigo",
) -> None:
    """Render a rounded dark-theme KPI metric card."""
    safe_tone = tone if tone in _VALID_TONES else "indigo"
    safe_label = html.escape(str(label))
    safe_value = html.escape(str(value))
    safe_icon = html.escape(str(icon))
    safe_sub = html.escape(str(subtitle)) if subtitle else ""
    sub_html = f'<div class="cxp-card-sub">{safe_sub}</div>' if safe_sub else ""

    st.markdown(
        f"""
        <div class="cxp-card cxp-tone-{safe_tone}">
            <div class="cxp-card-top">
                <span class="cxp-card-label">{safe_label}</span>
                <span class="cxp-card-icon">{safe_icon}</span>
            </div>
            <div class="cxp-card-value">{safe_value}</div>
            {sub_html}
        </div>
        """,
        unsafe_allow_html=True,
    )


def render_metric_row(cards: Sequence[dict[str, object]]) -> None:
    """Render a responsive row of metric cards across equal Streamlit columns."""
    if not cards:
        return
    cols = st.columns(len(cards))
    for col, spec in zip(cols, cards):
        with col:
            metric_card(
                label=str(spec["label"]),
                value=spec["value"],  # type: ignore[arg-type]
                subtitle=str(spec.get("subtitle", "")),
                icon=str(spec.get("icon", "📊")),
                tone=str(spec.get("tone", "indigo")),
            )
