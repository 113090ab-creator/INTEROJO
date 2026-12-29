"""C-site due-date report from the user's local order archive."""

from datetime import datetime, timedelta, timezone
import html
import json
from pathlib import Path
from subprocess import TimeoutExpired

import pandas as pd
import streamlit as st
import streamlit.components.v1 as components

from order_progress import read_report
from published_orders import latest_report, load_public_report, read_remote_report
from rework_targets import TARGET, load_targets, match_targets, read_targets, save_targets


DETAIL = "품목별 내역"
CUSTOMERS = "거래처별 오더"
STOCK = "국내·해외 안전재고"
ALL_DATES = "전체 납기일자"
RATES = ["누수규격 진도율", "사출 진도율"]
SHORTAGES = ["누수규격 부족", "사출 필요수량"]
HEADERS = {
    DETAIL: ["납기일자", "거래처", "이니셜", "품목코드", "품목명", "기준수량", *RATES, *SHORTAGES],
    CUSTOMERS: ["거래처", "오더수량", *RATES, *SHORTAGES],
    STOCK: ["안전재고 구분", *SHORTAGES],
}
MONTHLY = [
    "납기월", "오더수량", "누수규격 오더 부족", "누수규격 진도율", "누수규격 안전재고", "누수규격 합계",
    "사출 오더 부족", "사출 진도율", "사출 안전재고", "사출 합계",
]


@st.cache_data(ttl=300, max_entries=2, show_spinner="C관 APS와 수주 원장을 대조하고 있습니다.")
def load_report(root: Path) -> dict:
    return read_report(root)


@st.cache_data(ttl=240, max_entries=1, show_spinner=False)
def remote_report():
    return read_remote_report()


@st.fragment(run_every=300)
def refresh_public_orders():
    previous = st.session_state.get("published_order_view")
    fresh = latest_report(previous, load_public_report(), remote_report())
    st.session_state["published_order_view"] = fresh
    if previous is not None and fresh != previous:
        st.rerun()


def filter_rows(report: dict, view: str, month: str, query: str) -> list:
    if view == DETAIL:
        rows = [row for row in report["details"] if month == "전체" or row[0][:7] == month]
        fields = 5
    else:
        rows = report["customers" if view == CUSTOMERS else "stock"][month]
        fields = 1
    term = query.strip().casefold()
    return [row for row in rows if term in " ".join(row[:fields]).casefold()]


def clear_search() -> None:
    st.session_state["order_query"] = ""
    st.session_state["order_due"] = ALL_DATES
    st.session_state["only_targets"] = False
    st.session_state["only_external"] = False


def excel_safe(frame: pd.DataFrame) -> pd.DataFrame:
    return frame.map(lambda v: "'" + v if isinstance(v, str) and v.startswith("=") else v)


def manage_targets(report, excel_builder):
    try:
        entries = load_targets()
    except (OSError, ValueError):
        st.error("저장한 재작업 목록을 읽지 못했습니다. 목록을 다시 등록해 주세요.")
        entries = []
    matches, checks = match_targets(entries, report.get("aliases", []))
    with st.popover("재작업 목록", icon=":material/assignment:"):
        st.markdown(f"**등록 목록 {len(entries):,}행 · 재작업대상 {len(matches):,}건**")
        download_targets(checks, excel_builder)
        st.caption("모든 시트의 이니셜과 도수 포함 품목코드를 대조합니다. 자동 게시가 켜진 PC에서 목록을 변경하면 LOT와 대조 결과도 전체 공개됩니다. 생산수량에는 영향을 주지 않습니다.")
        for name in dict.fromkeys(row["파일"] for row in entries):
            st.text(name)
        files = st.file_uploader("최신 목록 선택", type=["xlsx"], accept_multiple_files=True,
                                 key="rework_upload", help="교체할 때 유지할 파일도 모두 선택하세요.")
        action = st.radio("반영 방법", ["기존 목록 교체", "기존 목록에 추가"], horizontal=True)
        if st.button("목록 반영", disabled=not files):
            try:
                incoming = [row for upload in files for row in read_targets(upload.name, upload.getvalue())]
                combined = (entries if action == "기존 목록에 추가" else []) + incoming
                unique = {tuple(sorted(row.items())): row for row in combined}
                save_targets(list(unique.values()))
            except Exception as exc:
                st.error(f"기존 목록을 유지했습니다. {exc}")
            else:
                st.rerun()
        if entries and st.button("목록 비우기", help="등록한 대상 표시만 지우며 원본 파일은 유지합니다."):
            save_targets([])
            st.rerun()
    return matches, checks


def download_targets(checks, excel_builder):
    if checks:
        st.download_button(
            "재작업 목록 전체 엑셀 다운로드",
            excel_builder(excel_safe(pd.DataFrame(checks)), sheet_name="재작업 목록"),
            file_name="C관_재작업목록_전체.xlsx",
            icon=":material/download:", on_click="ignore", key="download_all_targets",
            help="검색·납기 조건과 상관없이 미연결 건과 분할 LOT를 포함한 전체 등록 내역을 받습니다.",
        )


def render_targets(report, excel_builder, public):
    if public:
        matches = {tuple(report["details"][i][:5]) for i in report["target_rows"]}
        checks = report["checks"]
        with st.popover("재작업 목록", icon=":material/assignment:"):
            st.markdown(f"**등록 목록 {len(checks):,}행 · 재작업대상 {len(matches):,}건**")
            download_targets(checks, excel_builder)
    else:
        matches, checks = manage_targets(report, excel_builder)
    missing = sum(row["결과"] != TARGET for row in checks)
    if checks:
        with st.popover("목록 대조 내역"):
            st.caption("전체 납기 기준입니다. 같은 품목의 LOT가 여러 개여도 품목별 내역에는 한 번만 표시됩니다.")
            st.dataframe(pd.DataFrame(checks), hide_index=True, width="stretch", height=300)
    if missing:
        st.warning(f"목록 {missing:,}행을 한 품목으로 확정하지 못했습니다. 아래 대조 내역을 확인하세요.")
    return matches


def annotate_details(frame, report, matches):
    result = frame.copy()
    external = {tuple(row[:5]): sites for row, sites in zip(report["details"], report.get("external", []))}
    keys = list(frame.iloc[:, :5].itertuples(index=False, name=None))
    sites = [external.get(key, {}) for key in keys]
    result.insert(4, "작업구분", [TARGET if key in matches else "" for key in keys])
    result["타관 사출"] = [sum(values.values()) for values in sites]
    result["C관 사출"] = result["사출 필요수량"] - result["타관 사출"]
    result["타관 내역"] = [" · ".join(f"{site} {qty:,}" for site, qty in sorted(values.items())) for values in sites]
    return result


def clipboard_text(frame: pd.DataFrame) -> str:
    def cell(value):
        text = " ".join(str(value).splitlines()).replace("\t", " ")
        return "'" + text if isinstance(value, str) and text.lstrip().startswith(("=", "+", "-", "@")) else text

    return "\n".join("\t".join(map(cell, row)) for row in [frame.columns, *frame.itertuples(index=False, name=None)])


def copy_button(frame: pd.DataFrame) -> None:
    payload = json.dumps(clipboard_text(frame), ensure_ascii=True).replace("<", "\\u003c")
    components.html(
        """
        <style>
        body {margin:0}
        button {width:100%; height:39px; cursor:pointer; background:white; color:#244772;
                border:1px solid #becde0; border-radius:8px; font:600 14px "Malgun Gothic",sans-serif}
        button:hover {background:#eef5ff}
        </style>
        <button type="button" title="열 제목과 조회 결과를 엑셀에 붙여넣을 수 있습니다">표 복사</button>
        <script>
        const button = document.querySelector("button");
        const text = """ + payload + """;
        button.onclick = async () => {
            let ok = false;
            try {
                await navigator.clipboard.writeText(text);
                ok = true;
            } catch {
                const box = document.createElement("textarea");
                box.value = text;
                document.body.appendChild(box);
                box.select();
                try {ok = document.execCommand("copy")} finally {box.remove()}
            }
            button.textContent = ok ? "복사 완료" : "복사 권한 확인";
            setTimeout(() => button.textContent = "표 복사", 2200);
        };
        </script>
        """, height=40,
    )


def render_months(rows: list, month: str) -> None:
    header = "".join(f"<th scope='col'>{label}</th>" for label in MONTHLY)
    body = []
    for row in rows:
        cells = "".join(
            f"<td>{value:,}</td>" if isinstance(value, int) else f"<td>{html.escape(value)}</td>"
            for value in row[1:]
        )
        selected = "selected" if row[0] == month else ""
        body.append(f'<tr class="{selected}"><th scope="row">{html.escape(row[0])}</th>{cells}</tr>')
    st.html("""
        <style>
        .order-months {overflow:auto;border:1px solid #dbe3ee;border-radius:10px}
        .order-months table {width:100%;border-collapse:collapse;white-space:nowrap;
                             font-size:14px;color:#193553;font-variant-numeric:tabular-nums}
        .order-months :is(th,td) {padding:9px 12px;text-align:right;border:0;border-bottom:1px solid #e5ebf4}
        .order-months thead th {background:#1f466c;color:white;font-size:13px;font-weight:600}
        .order-months tr > :first-child {position:sticky;left:0;text-align:left}
        .order-months tbody th {background:#f5f8fc}
        .order-months tbody tr:last-child {font-weight:700}
        .order-months tbody tr.selected > * {background:#e2f4f1;color:#006659;font-weight:700}
        .order-months tbody tr:hover > * {background:#edf4ff}
        .order-months tbody :is(td:nth-child(4),td:nth-child(8)) {color:#00766c;font-weight:700}
        .order-months tr > :nth-child(7) {border-left:1px solid #dbe3ee}
        </style>
        <div class="order-months"><table aria-label="납기월별 오더와 부족수량">
        <thead><tr>""" + header + "</tr></thead><tbody>" + "".join(body) + "</tbody></table></div>"
    )


def render_orders(root: Path | None, excel_builder, *, auto_refresh=False) -> None:
    public = root is None
    st.html("""
        <style>
        .shortage-heading [role="heading"] {
            font-size: 27px; font-weight: 800; color: #172D50; letter-spacing: -0.04em;
        }
        .order-sources {
            display: flex; flex-wrap: wrap; gap: 4px 24px; padding-bottom: 8px;
            font-size: 14px; color: #52647D;
        }
        button[data-testid="stBaseButton-segmented_controlActive"] {
            color: white; border-color: #244772; background: #244772;
        }
        @media (max-width: 760px) {
            .shortage-heading [role="heading"] {font-size: 20px}
            .order-sources, .st-key-order_view button p {font-size: 13px}
        }
        </style>
    """)
    with st.container(horizontal=True, vertical_alignment="center"):
        with st.container():
            st.markdown(
                '<div class="shortage-heading"><div role="heading" aria-level="1">C관 오더 진도율</div></div>',
                unsafe_allow_html=True,
            )
        if st.button("최신 조회", icon=":material/refresh:", key="orders_refresh") and not public:
            load_report.clear()
    try:
        if public and auto_refresh:
            refresh_public_orders()
            report = st.session_state["published_order_view"]
        else:
            report = load_public_report() if public else load_report(root)
    except (OSError, ValueError, TimeoutExpired, KeyError) as exc:
        st.error("게시된 오더 자료를 불러오지 못했습니다." if public else f"99. DB에서 오더를 불러오지 못했습니다. {exc}")
        return

    def stamp(key):
        return report[key][:19].replace("T", " ")

    st.markdown(
        f'<div class="order-sources"><span>APS 기준 {html.escape(stamp("asof"))}</span>'
        f'<span>수주 API 수집 {html.escape(stamp("orders_at"))}</span><span>수량 단위 개</span></div>',
        unsafe_allow_html=True,
    )
    if report["asof"][:10] != datetime.now(timezone(timedelta(hours=9))).date().isoformat():
        st.warning("오늘 기준 APS가 없어 마지막 수집본을 표시합니다. 기준일을 확인하세요.")
    if report.get("collected") and report["orders_at"] > report["collected"]:
        st.caption("수주가 APS 수집 이후 갱신되었습니다. 부족수량은 표시된 APS 기준입니다.")
    months = ["전체", *[row[0] for row in report["monthly"][:-1]]]
    month = st.session_state.get("order_month", "전체")
    if month not in months:
        st.session_state.pop("order_month", None)
        month = "전체"
    render_months(report["monthly"], month)

    view = st.segmented_control(
        "조회 구분", [DETAIL, CUSTOMERS, STOCK], default=DETAIL, key="order_view",
        label_visibility="collapsed", width="stretch", on_change=clear_search,
    ) or DETAIL
    if view == DETAIL:
        with st.container(horizontal=True, vertical_alignment="center"):
            matches = render_targets(report, excel_builder, public)
            targets_only = st.checkbox("재작업대상만", key="only_targets")
            external_only = st.checkbox("타관 사출만", key="only_external")
            st.caption("사출 필요수량은 C관과 타관의 합계입니다.")
    with st.container(horizontal=True, vertical_alignment="bottom"):
        month = st.selectbox("납기월", months, format_func=lambda m: "전체 월" if m == "전체" else m,
                             key="order_month", width=165)
        query = st.text_input(
            "검색", key="order_query", icon=":material/search:",
            placeholder={DETAIL: "거래처, 이니셜, 품목코드 또는 품목명", CUSTOMERS: "거래처명", STOCK: "국내 또는 해외"}[view],
        )
        rows = filter_rows(report, view, month, query)
        if view == DETAIL:
            dates = [ALL_DATES, *sorted({r[0] for r in rows})]
            if st.session_state.get("order_due", ALL_DATES) not in dates:
                st.session_state["order_due"] = ALL_DATES
            due = st.selectbox("납기일자", dates, key="order_due", width=185)
            if due != ALL_DATES:
                rows = [r for r in rows if r[0] == due]
        st.button("검색 지우기", key="order_clear", on_click=clear_search, icon=":material/restart_alt:")

    frame = pd.DataFrame(rows, columns=HEADERS[view])
    if view == DETAIL:
        frame = annotate_details(frame, report, matches)
        if targets_only:
            frame = frame[frame["작업구분"] == TARGET]
        if external_only:
            frame = frame[frame["타관 사출"] > 0]
    if frame.empty:
        st.info("조회 결과가 없습니다. 납기월이나 검색어를 변경해 보세요.")
        return
    with st.container(horizontal=True, vertical_alignment="center"):
        with st.container():
            summary = f"**{len(frame):,}건**　 누수규격 부족 **{frame[SHORTAGES[0]].sum():,}**　 사출 필요 **{frame[SHORTAGES[1]].sum():,}**"
            if view == DETAIL:
                summary += f"　 타관 사출 **{frame['타관 사출'].sum():,}**　 재작업대상 **{frame['작업구분'].eq(TARGET).sum():,}건**"
            st.markdown(summary)
        with st.container(width=112):
            copy_button(frame)
        st.download_button("엑셀 다운로드", excel_builder(excel_safe(frame), sheet_name=view),
                           file_name=f"C관_{view}_{month}.xlsx", icon=":material/download:", on_click="ignore")

    display = frame.copy()
    config = {}
    for col in [*SHORTAGES, "기준수량", "오더수량", "타관 사출", "C관 사출"]:
        if col in display:
            display[col] = pd.to_numeric(display[col], errors="coerce").astype("Int64")
            config[col] = st.column_config.NumberColumn(width=110, format="localized")
    for col in RATES:
        if col in display:
            config[col] = st.column_config.TextColumn(width=119)
    if view == DETAIL:
        config.update({"납기일자": st.column_config.Column(width=106, pinned=True),
                       "거래처": st.column_config.Column(width=123), "이니셜": st.column_config.Column(width=85),
                       "품목코드": st.column_config.Column(width=84), "품목명": st.column_config.Column(width=190),
                       "작업구분": st.column_config.Column(width=95)})
        display.insert(display.columns.get_loc("타관 사출"), "타관 사출 내역", display.pop("타관 내역"))
        display = display.drop(columns="타관 사출")
        config["타관 사출 내역"] = st.column_config.Column(width=118)
        display = display.style.map(
            lambda value: "background-color:#FFF0D3;color:#914300" if value == TARGET else "", subset=["작업구분"]
        ).map(lambda value: "background-color:#E1F4F1;color:#006359" if value else "", subset=["타관 사출 내역"])
    st.dataframe(display, hide_index=True, column_config=config, width="stretch",
                 height=min(570, 38 + len(frame) * 35), key=f"orders_table_{view}")
    if view == STOCK:
        st.caption("안전재고 부족수량은 월별 오더 진도율에서 제외됩니다.")
    else:
        st.caption("진도율 = (오더수량 − 공정별 부족수량) ÷ 오더수량 × 100　·　부족이 오더 이상이면 0%, 기준수량 미확인 시 —")
    with st.expander("수량 기준과 데이터 출처"):
        st.write("월별·거래처별 오더 진도율은 안전재고를 제외합니다. 품목별 내역의 기준수량은 수주 오더수량이며, 국내 생산요청 건은 원장의 요청수량입니다.")
        st.write("99. DB에서 정상 수집된 C관 APS와 수주 API 자료를 사용합니다. 각 자료의 기준시각은 상단에 표시됩니다.")
        st.write("C관 누수규격 공정과 동일한 APS 수요의 타관 사출을 더해 사출 진도율을 계산합니다. 포장만 C관에서 하는 타관 제품은 제외합니다.")
        st.write("한 도수라도 등록 목록에 있으면 품목 행에 재작업대상을 표시합니다. 행의 수량은 해당 품목 전체 기준입니다. 대상 도수와 LOT는 목록 대조 내역에서 확인하세요.")
        st.write("전산 처리 완료 여부는 자동 판정하지 않습니다. 재작업 표시는 등록된 목록 기준입니다.")
