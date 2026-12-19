"""Modern tabbed Streamlit dashboard with floating bottom-right chat popup.

Communicates strictly with the FastAPI backend over HTTP (never imports backend/agent).

Run:
    uv run streamlit run src/reccur/ui/dashboard.py
"""

from __future__ import annotations

import json
import os
from datetime import date
from typing import Any

import altair as alt
import httpx
import pandas as pd
import streamlit as st

from reccur.ui.api_client import DEFAULT_API_BASE_URL, ReccurAPIClient

_CUSTOM_CSS = """
<style>
    @import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&display=swap');

    html, body, [class*="css"] {
        font-family: 'Inter', system-ui, -apple-system, sans-serif;
    }

    .block-container {
        padding-top: 1.5rem;
        padding-bottom: 5rem;
        max-width: 1240px;
    }
    #MainMenu, footer { visibility: hidden; }

    section[data-testid="stSidebar"] {
        border-right: 1px solid rgba(148, 163, 184, 0.14);
        background: linear-gradient(180deg, #0F172A 0%, #0B1120 100%);
    }

    /* Hero header card */
    .reccur-hero {
        background: linear-gradient(
            135deg,
            rgba(99, 102, 241, 0.18) 0%,
            rgba(20, 184, 166, 0.10) 100%
        );
        border: 1px solid rgba(99, 102, 241, 0.28);
        border-radius: 16px;
        padding: 1.35rem 1.6rem;
        margin-bottom: 1.25rem;
    }
    .reccur-hero-title {
        font-size: 1.75rem;
        font-weight: 700;
        letter-spacing: -0.025em;
        color: #F8FAFC;
        margin: 0;
        line-height: 1.2;
    }
    .reccur-hero-sub {
        color: #94A3B8;
        font-size: 0.92rem;
        margin: 0.35rem 0 0 0;
    }

    /* KPI cards */
    .kpi-grid {
        display: grid;
        grid-template-columns: repeat(4, minmax(0, 1fr));
        gap: 0.9rem;
        margin-bottom: 1.25rem;
    }
    @media (max-width: 900px) {
        .kpi-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
    }
    .kpi-card {
        background: rgba(17, 24, 39, 0.85);
        border: 1px solid rgba(148, 163, 184, 0.16);
        border-radius: 14px;
        padding: 1rem 1.15rem;
        transition: border-color 0.18s ease, transform 0.18s ease;
    }
    .kpi-card:hover {
        border-color: rgba(99, 102, 241, 0.55);
        transform: translateY(-1px);
    }
    .kpi-label {
        font-size: 0.78rem;
        font-weight: 500;
        text-transform: uppercase;
        letter-spacing: 0.05em;
        color: #94A3B8;
        margin-bottom: 0.35rem;
    }
    .kpi-value {
        font-size: 1.65rem;
        font-weight: 700;
        letter-spacing: -0.02em;
        color: #F8FAFC;
        line-height: 1.15;
    }
    .kpi-hint {
        font-size: 0.78rem;
        color: #64748B;
        margin-top: 0.25rem;
    }

    /* Pill-style tabs */
    div[data-baseweb="tab-list"] {
        gap: 0.4rem;
        background: rgba(17, 24, 39, 0.75);
        border: 1px solid rgba(148, 163, 184, 0.14);
        border-radius: 12px;
        padding: 0.3rem;
    }
    button[data-baseweb="tab"] {
        border-radius: 9px !important;
        padding: 0.45rem 0.95rem !important;
        font-weight: 500 !important;
        color: #94A3B8 !important;
    }
    button[data-baseweb="tab"][aria-selected="true"] {
        background: rgba(99, 102, 241, 0.22) !important;
        color: #F8FAFC !important;
    }

    .status-pill {
        display: inline-block;
        padding: 0.18rem 0.6rem;
        border-radius: 999px;
        font-size: 0.74rem;
        font-weight: 600;
        letter-spacing: 0.02em;
    }
    .pill-ok {
        background: rgba(20, 184, 166, 0.16);
        color: #2DD4BF;
        border: 1px solid rgba(20, 184, 166, 0.35);
    }
    .pill-err {
        background: rgba(244, 63, 94, 0.16);
        color: #FB7185;
        border: 1px solid rgba(244, 63, 94, 0.35);
    }
    .sidebar-brand {
        font-size: 1.2rem;
        font-weight: 700;
        letter-spacing: -0.02em;
        color: #F8FAFC;
        margin-bottom: 0.15rem;
    }
    .sidebar-tagline {
        font-size: 0.8rem;
        color: #64748B;
        margin-bottom: 0.9rem;
    }

    /* Floating bottom-right chat launcher button (wraps Streamlit popover) */
    div[data-testid="stVerticalBlock"]:has(> div.element-container span.reccur-fab-anchor)
        div[data-testid="stPopover"] {
        position: fixed !important;
        bottom: 1.4rem !important;
        right: 1.6rem !important;
        z-index: 9999 !important;
        width: auto !important;
    }
    div[data-testid="stVerticalBlock"]:has(> div.element-container span.reccur-fab-anchor)
        div[data-testid="stPopover"] button {
        background: linear-gradient(135deg, #6366F1 0%, #4F46E5 100%) !important;
        color: #FFFFFF !important;
        border: 1px solid rgba(255, 255, 255, 0.22) !important;
        border-radius: 999px !important;
        padding: 0.6rem 1.15rem !important;
        font-weight: 600 !important;
        box-shadow: 0 10px 28px rgba(79, 70, 229, 0.45) !important;
        transition: transform 0.16s ease, box-shadow 0.16s ease !important;
    }
    div[data-testid="stVerticalBlock"]:has(> div.element-container span.reccur-fab-anchor)
        div[data-testid="stPopover"] button:hover {
        transform: translateY(-2px) !important;
        box-shadow: 0 14px 34px rgba(79, 70, 229, 0.6) !important;
    }
    div[data-testid="stPopoverBody"] {
        width: min(460px, 92vw) !important;
        max-width: 92vw !important;
        padding: 0.75rem 0.85rem !important;
        background: #0F172A !important;
        border: 1px solid rgba(148, 163, 184, 0.25) !important;
        border-radius: 14px !important;
        box-shadow: 0 18px 48px rgba(0, 0, 0, 0.55) !important;
    }
    div[data-testid="stPopoverBody"] [data-testid="stVerticalBlock"] {
        gap: 0.45rem !important;
    }
    div[data-testid="stPopoverBody"] [data-testid="stForm"] {
        border: none !important;
        padding: 0 !important;
        background: transparent !important;
    }
    div[data-testid="stPopoverBody"] [data-testid="stChatMessage"] {
        padding: 0.45rem 0.65rem !important;
        gap: 0.55rem !important;
        background: rgba(30, 41, 59, 0.55) !important;
        border-radius: 10px !important;
    }
    div[data-testid="stPopoverBody"] [data-testid="stExpander"] details {
        border-color: rgba(148, 163, 184, 0.16) !important;
    }
</style>
"""

_STATUS_BADGE = {
    "active": "🟢 Active",
    "cancelled": "⚪ Cancelled",
    "stale": "🟡 Stale",
}

_CHAT_STARTERS = [
    "Monthly spend per currency?",
    "Active subscriptions?",
    "Upcoming in 30 days?",
    "Which look stale?",
]


def _format_http_error(exc: Exception) -> str:
    if isinstance(exc, httpx.HTTPStatusError):
        try:
            detail = exc.response.json().get("detail", exc.response.text)
        except Exception:
            detail = exc.response.text
        return f"API error ({exc.response.status_code}): {detail}"
    return f"Request failed: {exc}"


def _render_kpi_cards(
    *,
    active_count: int,
    total_count: int,
    pending_reviews: int,
    currency_count: int,
    upcoming_count: int,
) -> None:
    st.markdown(
        f"""
        <div class="kpi-grid">
            <div class="kpi-card">
                <div class="kpi-label">Active Subscriptions</div>
                <div class="kpi-value">{active_count}</div>
                <div class="kpi-hint">{total_count} tracked total</div>
            </div>
            <div class="kpi-card">
                <div class="kpi-label">Upcoming (30d)</div>
                <div class="kpi-value">{upcoming_count}</div>
                <div class="kpi-hint">Scheduled renewals</div>
            </div>
            <div class="kpi-card">
                <div class="kpi-label">Currencies</div>
                <div class="kpi-value">{currency_count}</div>
                <div class="kpi-hint">Grouped, no FX mixing</div>
            </div>
            <div class="kpi-card">
                <div class="kpi-label">Pending Review</div>
                <div class="kpi-value">{pending_reviews}</div>
                <div class="kpi-hint">Human-in-the-loop queue</div>
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )


def _render_subscriptions_tab(client: ReccurAPIClient) -> None:
    left, right = st.columns([2, 1.3])
    with left:
        status_choice = st.segmented_control(
            "Status",
            options=["All", "Active", "Cancelled", "Stale"],
            default="All",
            label_visibility="collapsed",
        )
    with right:
        search = st.text_input(
            "Search",
            placeholder="Search merchant or plan...",
            label_visibility="collapsed",
        )

    chosen = None if (not status_choice or status_choice == "All") else status_choice.lower()
    try:
        rows = client.list_subscriptions(status=chosen)
    except Exception as exc:
        st.error(_format_http_error(exc))
        return

    if search.strip():
        needle = search.strip().lower()
        rows = [
            r
            for r in rows
            if needle in (r.get("display_name") or "").lower()
            or needle in (r.get("plan_name") or "").lower()
        ]

    if not rows:
        st.info("No matching subscriptions. Load the demo dataset from the sidebar to populate.")
        return

    df = pd.DataFrame(rows)
    df["status_label"] = df["status"].map(lambda s: _STATUS_BADGE.get(s, s))
    df["price"] = df.apply(
        lambda r: f"{r['currency']} {r['amount']}" if r["amount"] is not None else "—",
        axis=1,
    )
    display_df = df[
        [
            "display_name",
            "plan_name",
            "price",
            "frequency",
            "status_label",
            "account_hint",
            "last_charge_date",
            "next_renewal_date",
        ]
    ]
    st.dataframe(
        display_df,
        width="stretch",
        hide_index=True,
        column_config={
            "display_name": st.column_config.TextColumn("Merchant", width="medium"),
            "plan_name": st.column_config.TextColumn("Plan"),
            "price": st.column_config.TextColumn("Amount"),
            "frequency": st.column_config.TextColumn("Cycle"),
            "status_label": st.column_config.TextColumn("Status"),
            "account_hint": st.column_config.TextColumn("Account"),
            "last_charge_date": st.column_config.TextColumn("Last Charged"),
            "next_renewal_date": st.column_config.TextColumn("Next Renewal"),
        },
    )


def _render_upcoming_tab(client: ReccurAPIClient, as_of: str | None) -> None:
    days = st.slider("Look-ahead window (days)", min_value=7, max_value=180, value=30, step=1)
    try:
        rows = client.list_upcoming_payments(days=days, as_of=as_of)
    except Exception as exc:
        st.error(_format_http_error(exc))
        return

    if not rows:
        st.info(
            f"No active renewals in the next {days} days. "
            "Try enabling **Custom reference date** in the sidebar (e.g., `2026-09-01`)."
        )
        return

    st.caption(f"Showing **{len(rows)}** scheduled renewal(s) within {days} days.")
    df = pd.DataFrame(rows)
    df["price"] = df.apply(
        lambda r: f"{r['currency']} {r['amount']}" if r["amount"] is not None else "—",
        axis=1,
    )
    st.dataframe(
        df[["next_renewal_date", "display_name", "plan_name", "price", "frequency"]],
        width="stretch",
        hide_index=True,
        column_config={
            "next_renewal_date": st.column_config.TextColumn("Renewal Date"),
            "display_name": st.column_config.TextColumn("Merchant", width="medium"),
            "plan_name": st.column_config.TextColumn("Plan"),
            "price": st.column_config.TextColumn("Amount"),
            "frequency": st.column_config.TextColumn("Cycle"),
        },
    )


def _spend_chart(entry: dict[str, Any]) -> alt.Chart:
    cur = entry["currency"]
    data = pd.DataFrame(
        [
            {"Metric": "Monthly Recurring", "Amount": float(entry["monthly_recurring"])},
            {"Metric": "Net Spend", "Amount": float(entry["net_spend"])},
            {"Metric": "Yearly Recurring", "Amount": float(entry["yearly_recurring"])},
        ]
    )
    return (
        alt.Chart(data)
        .mark_bar(cornerRadiusTopRight=6, cornerRadiusBottomRight=6, height=30)
        .encode(
            x=alt.X("Amount:Q", title=f"Amount ({cur})", axis=alt.Axis(gridColor="#1E293B")),
            y=alt.Y("Metric:N", title=None, sort=None),
            color=alt.Color(
                "Metric:N",
                legend=None,
                scale=alt.Scale(
                    domain=["Monthly Recurring", "Net Spend", "Yearly Recurring"],
                    range=["#6366F1", "#14B8A6", "#F59E0B"],
                ),
            ),
            tooltip=[
                alt.Tooltip("Metric:N"),
                alt.Tooltip("Amount:Q", format=",.2f", title=cur),
            ],
        )
        .properties(height=185, background="transparent")
        .configure_view(stroke=None)
        .configure_axis(labelColor="#CBD5E1", titleColor="#94A3B8", domainColor="#334155")
    )


def _render_spend_tab(client: ReccurAPIClient) -> None:
    try:
        payload = client.get_spend_summary()
    except Exception as exc:
        st.error(_format_http_error(exc))
        return

    currencies: list[dict[str, Any]] = payload.get("currencies", [])
    if not currencies:
        st.info("No spend data yet. Load the demo dataset from the sidebar first.")
        return

    st.caption("Totals are grouped separately per currency — no FX conversion applied.")
    for entry in currencies:
        cur = entry["currency"]
        with st.container(border=True):
            st.markdown(f"#### {cur} · {entry['active_subscriptions']} active subscription(s)")
            c1, c2, c3 = st.columns(3)
            c1.metric("Monthly Recurring", f"{cur} {entry['monthly_recurring']}")
            c2.metric("Net Spend (charges − refunds)", f"{cur} {entry['net_spend']}")
            c3.metric("Yearly Recurring", f"{cur} {entry['yearly_recurring']}")
            st.altair_chart(_spend_chart(entry), width="stretch")


def _render_review_tab(client: ReccurAPIClient) -> None:
    show_resolved = st.toggle("Show resolved items", value=False)
    try:
        rows = client.list_review_items(resolved=None if show_resolved else False)
    except Exception as exc:
        st.error(_format_http_error(exc))
        return

    if not rows:
        st.success("All caught up — the review queue is empty.")
        return

    for row in rows:
        review_id = row["id"]
        badge = "RESOLVED" if row["resolved"] else "PENDING"
        title = f"#{review_id} · {row['email_id']} · {row['reason'].replace('_', ' ')} · {badge}"
        with st.expander(title, expanded=not row["resolved"]):
            st.caption(
                f"Created `{row['created_at']}` · Resolved by: **{row['resolved_by'] or '—'}**"
            )
            items_json = st.text_area(
                "Extracted items JSON (keep, edit, or delete entries before Save Edit)",
                value=json.dumps(row["extracted_json"], indent=2),
                height=190,
                key=f"review_json_{review_id}",
                disabled=row["resolved"],
            )
            email_type = st.selectbox(
                "Email type",
                options=[
                    "receipt",
                    "renewal_reminder",
                    "trial_ending",
                    "payment_failed",
                    "refund",
                    "cancellation",
                    "price_change",
                ],
                index=0,
                key=f"review_type_{review_id}",
                disabled=row["resolved"],
            )
            if row["resolved"]:
                continue

            col1, col2, col3, _ = st.columns([1.1, 1.1, 0.9, 2.9])
            if col1.button("Save Edit", type="primary", key=f"edit_{review_id}", width="stretch"):
                try:
                    parsed_items = json.loads(items_json)
                    res = client.edit_review(review_id, email_type=email_type, items=parsed_items)
                    st.success(f"Saved! Persisted {res['items_persisted']} item(s).")
                    st.rerun()
                except json.JSONDecodeError as exc:
                    st.error(f"Invalid JSON: {exc}")
                except Exception as exc:
                    st.error(_format_http_error(exc))

            if col2.button("Approve", key=f"approve_{review_id}", width="stretch"):
                try:
                    res = client.approve_review(review_id)
                    st.success(f"Approved! Persisted {res['items_persisted']} item(s).")
                    st.rerun()
                except Exception as exc:
                    st.error(_format_http_error(exc))

            if col3.button("Drop", key=f"drop_{review_id}", width="stretch"):
                try:
                    client.drop_review(review_id)
                    st.warning("Item dropped.")
                    st.rerun()
                except Exception as exc:
                    st.error(_format_http_error(exc))


def _ask_chat_stream(
    client: ReccurAPIClient,
    question: str,
    as_of: str | None,
    placeholder: Any,
) -> None:
    st.session_state["chat_messages"].append({"role": "user", "content": question})
    chunks: list[str] = []
    tool_calls: list[dict[str, Any]] = []
    ungrounded: list[str] = []
    final_answer = ""

    try:
        with placeholder.container(), st.chat_message("assistant"):
            status_box = st.empty()
            text_box = st.empty()
            for event in client.stream_chat(question, as_of=as_of):
                etype = event.get("type")
                if etype == "tool_call":
                    status_box.caption(f"Calling `{event.get('name')}`...")
                elif etype == "tool_result":
                    status_box.caption(f"Got result from `{event.get('name')}`...")
                elif etype == "token":
                    status_box.empty()
                    chunks.append(event.get("text", ""))
                    text_box.markdown("".join(chunks) + " ▌")
                elif etype == "done":
                    status_box.empty()
                    final_answer = event.get("answer") or "".join(chunks)
                    tool_calls = event.get("tool_calls", [])
                    ungrounded = event.get("ungrounded_numbers", [])
                    text_box.markdown(final_answer)
                elif etype == "error":
                    status_box.empty()
                    final_answer = f"API error: {event.get('detail', 'Unknown error')}"
                    text_box.error(final_answer)
    except Exception as exc:
        final_answer = _format_http_error(exc)

    st.session_state["chat_messages"].append(
        {
            "role": "assistant",
            "content": final_answer or "".join(chunks),
            "tool_calls": tool_calls,
            "ungrounded_numbers": ungrounded,
        }
    )


def _render_chat_body(
    client: ReccurAPIClient,
    as_of: str | None,
    *,
    key_prefix: str,
    history_height: int,
    show_full_tools: bool = False,
) -> None:
    stream_slot = st.empty()
    pending_question: str | None = None

    if not st.session_state["chat_messages"]:
        cols = st.columns(2)
        for idx, starter in enumerate(_CHAT_STARTERS):
            if cols[idx % 2].button(
                starter,
                key=f"{key_prefix}_starter_{idx}",
                width="stretch",
            ):
                pending_question = starter
    else:
        history = st.container(height=history_height, border=False)
        with history:
            for msg in st.session_state["chat_messages"]:
                with st.chat_message(msg["role"]):
                    st.markdown(msg["content"])
                    if msg.get("ungrounded_numbers"):
                        st.warning("Ungrounded: " + ", ".join(msg["ungrounded_numbers"]))
                    if msg.get("tool_calls"):
                        with st.expander("Tools used"):
                            if show_full_tools:
                                st.json(msg["tool_calls"])
                            else:
                                st.caption(", ".join(f"`{tc['name']}`" for tc in msg["tool_calls"]))
            stream_slot = st.empty()

    with st.form(f"{key_prefix}_form", clear_on_submit=True, border=False):
        in_col, btn_col = st.columns([4.2, 1.0])
        with in_col:
            question = st.text_input(
                "Question",
                placeholder="Ask about spend, renewals, stale...",
                label_visibility="collapsed",
            )
        with btn_col:
            submitted = st.form_submit_button("Send", type="primary", width="stretch")

    chosen = pending_question or (question.strip() if submitted and question.strip() else None)
    if chosen:
        _ask_chat_stream(client, chosen, as_of, stream_slot)
        st.rerun()


@st.dialog(
    "Reccur Assistant",
    width="large",
    on_dismiss=lambda: st.session_state.update(chat_dialog_open=False),
)
def _open_full_chat_dialog(client: ReccurAPIClient, as_of: str | None) -> None:
    h1, h2, h3 = st.columns([5, 1, 1])
    with h1:
        st.caption("Grounded strictly in SQL tools · Full-size view")
    with h2:
        if st.button("Clear", key="dlg_clear", width="stretch"):
            st.session_state["chat_messages"] = []
            st.rerun()
    with h3:
        if st.button("Close", key="dlg_close", width="stretch"):
            st.session_state["chat_dialog_open"] = False
            st.rerun()

    _render_chat_body(
        client,
        as_of,
        key_prefix="dlg_chat",
        history_height=460,
        show_full_tools=True,
    )


def _render_floating_chat(client: ReccurAPIClient, as_of: str | None) -> None:
    if "chat_messages" not in st.session_state:
        st.session_state["chat_messages"] = []
    if st.session_state.get("chat_dialog_open"):
        _open_full_chat_dialog(client, as_of)

    with st.container():
        st.markdown('<span class="reccur-fab-anchor"></span>', unsafe_allow_html=True)
        with st.popover("💬 Ask AI"):
            h1, h2, h3 = st.columns([3.0, 1.0, 1.0])
            with h1:
                st.markdown("**Reccur Assistant**")
                st.caption("SQL-grounded")
            with h2:
                if st.button("⤢ Full", key="chat_expand", width="stretch"):
                    st.session_state["chat_dialog_open"] = True
                    st.rerun()
            with h3:
                if st.button("Clear", key="chat_clear", width="stretch"):
                    st.session_state["chat_messages"] = []
                    st.rerun()

            _render_chat_body(
                client,
                as_of,
                key_prefix="pop_chat",
                history_height=380,
                show_full_tools=False,
            )


def main() -> None:
    st.set_page_config(
        page_title="Reccur — Subscription Tracker",
        page_icon="💳",
        layout="wide",
    )
    st.markdown(_CUSTOM_CSS, unsafe_allow_html=True)

    with st.sidebar:
        st.markdown('<div class="sidebar-brand">💳 Reccur</div>', unsafe_allow_html=True)
        st.markdown(
            '<div class="sidebar-tagline">Agentic subscription & payment tracker</div>',
            unsafe_allow_html=True,
        )

        api_url = st.text_input(
            "FastAPI Base URL",
            value=os.getenv("RECCUR_API_URL", DEFAULT_API_BASE_URL),
        )
        client = ReccurAPIClient(api_url)
        try:
            health = client.health()
            st.markdown(
                f'<span class="status-pill pill-ok">● API {health.get("status", "ok")}</span>',
                unsafe_allow_html=True,
            )
        except Exception:
            st.markdown(
                '<span class="status-pill pill-err">● API offline</span>',
                unsafe_allow_html=True,
            )

        st.divider()
        st.markdown("**Load Demo Dataset**")
        demo_split = st.selectbox("Dataset split", options=["test", "train"], index=0)
        if demo_split == "test":
            st.caption("`test`: 56 cached responses (best for 0-call demo).")
        else:
            st.caption("`train`: 4 cached `extract_v2` responses (enable live calls for more).")
        demo_limit = st.slider("Max emails per scan", min_value=1, max_value=50, value=30)
        replace_existing = st.toggle("Replace existing data", value=True)
        allow_live = st.toggle("Allow live Gemini calls", value=False)
        if st.button("Load Demo Dataset", type="primary", width="stretch"):
            with st.spinner("Scanning emails via FastAPI..."):
                try:
                    summary = client.scan(
                        split=demo_split,
                        limit=demo_limit,
                        allow_live_calls=allow_live,
                        reset_existing=replace_existing,
                    )
                    st.session_state["last_scan_summary"] = (demo_split, summary)
                    st.rerun()
                except Exception as exc:
                    st.error(_format_http_error(exc))

        if "last_scan_summary" in st.session_state:
            scanned_split, s = st.session_state["last_scan_summary"]
            st.success(
                f"Loaded **`{scanned_split}`**: Scanned **{s['scanned']}** · "
                f"Persisted **{s['persisted']}** · Review **{s['review_queue']}** · "
                f"Filtered **{s['filtered_out']}** · Dupes **{s['duplicates']}** · "
                f"Skipped uncached **{s['skipped_uncached']}**"
            )

        st.divider()
        st.markdown("**Time Context**")
        use_custom_date = st.toggle("Custom reference date", value=False)
        as_of_str: str | None = None
        if use_custom_date:
            selected_date = st.date_input("Reference date", value=date(2026, 9, 1))
            as_of_str = selected_date.isoformat()

    st.markdown(
        """
        <div class="reccur-hero">
            <h1 class="reccur-hero-title">Reccur Dashboard</h1>
            <p class="reccur-hero-sub">
                LangGraph extraction · Gemini structured output · FastAPI · PostgreSQL 16
            </p>
        </div>
        """,
        unsafe_allow_html=True,
    )

    try:
        all_subs = client.list_subscriptions()
        active_subs = [s for s in all_subs if s.get("status") == "active"]
        pending_reviews = client.list_review_items(resolved=False)
        upcoming = client.list_upcoming_payments(days=30, as_of=as_of_str)
        spend = client.get_spend_summary().get("currencies", [])
        _render_kpi_cards(
            active_count=len(active_subs),
            total_count=len(all_subs),
            pending_reviews=len(pending_reviews),
            currency_count=len(spend),
            upcoming_count=len(upcoming),
        )
    except Exception:
        pass

    tab_subs, tab_upcoming, tab_spend, tab_review = st.tabs(
        ["Subscriptions", "Upcoming Payments", "Spend", "Review Queue"]
    )
    with tab_subs:
        _render_subscriptions_tab(client)
    with tab_upcoming:
        _render_upcoming_tab(client, as_of_str)
    with tab_spend:
        _render_spend_tab(client)
    with tab_review:
        _render_review_tab(client)

    # Floating bottom-right chat popup
    _render_floating_chat(client, as_of_str)


if __name__ == "__main__":
    main()
