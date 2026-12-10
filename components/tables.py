"""Styled dataframe rendering helper for ClassXP."""

from __future__ import annotations

from typing import Any

import pandas as pd
import streamlit as st


def render_styled_dataframe(
    df: pd.DataFrame,
    *,
    empty_message: str = "No records found.",
    column_config: dict[str, Any] | None = None,
    hide_index: bool = True,
    height: int | None = None,
) -> None:
    """Render a consistently styled Streamlit dataframe with an empty-state fallback."""
    if df is None or df.empty:
        st.info(empty_message)
        return

    kwargs: dict[str, Any] = {
        "use_container_width": True,
        "hide_index": hide_index,
    }
    if column_config:
        kwargs["column_config"] = column_config
    if height is not None:
        kwargs["height"] = height

    st.dataframe(df, **kwargs)
