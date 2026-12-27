import glob
import os
import re
import numpy as np
import pandas as pd
import pydeck as pdk
import streamlit as st

st.set_page_config(
    page_title="Noida Offline Traffic Estimator",
    page_icon="🚦",
    layout="wide",
)

DAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def extract_sector_num(name: str) -> int:
    m = re.search(r"Sector[_\s]*(\d+)", str(name), re.IGNORECASE)
    return int(m.group(1)) if m else 999


def traffic_status(congestion_pct: float) -> tuple[str, list[int]]:
    """Returns (status_label, [R, G, B, A]) based on % speed drop from free flow."""
    if pd.isna(congestion_pct):
        return "No Data", [148, 163, 184, 180]
    if congestion_pct < 10:
        return "Free Flow", [34, 197, 94, 210]
    if congestion_pct < 20:
        return "Light Traffic", [132, 204, 22, 210]
    if congestion_pct < 30:
        return "Moderate Congestion", [245, 158, 11, 220]
    if congestion_pct < 45:
        return "Heavy Congestion", [239, 68, 68, 230]
    return "Severe Jam", [153, 27, 27, 240]


def preprocess_dataframe(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    df["Timestamp"] = pd.to_datetime(df["Timestamp_IST"], errors="coerce")
    df = df.dropna(subset=["Timestamp", "Latitude", "Longitude", "Current_Speed_KMPH", "FreeFlow_Speed_KMPH"])
    df["Date"] = df["Timestamp"].dt.date
    df["Hour"] = df["Timestamp"].dt.hour
    df["DayNum"] = df["Timestamp"].dt.dayofweek
    df["DayName"] = df["Timestamp"].dt.day_name()
    df["DayType"] = np.where(df["DayNum"].isin([5, 6]), "Weekend", "Weekday")
    df["Sector_Num"] = df["Sector"].apply(extract_sector_num)

    ff = df["FreeFlow_Speed_KMPH"].replace(0, np.nan)
    df["Speed_Ratio"] = (df["Current_Speed_KMPH"] / ff).clip(lower=0.05, upper=1.0)
    df["Congestion_Pct"] = ((1.0 - df["Speed_Ratio"]).clip(lower=0.0)) * 100.0
    df["Time_Multiplier"] = (1.0 / df["Speed_Ratio"]).clip(lower=1.0, upper=5.0)
    df["Route_Delay_Sec"] = pd.to_numeric(df["Route_Delay_Sec"], errors="coerce").fillna(0.0)
    return df


@st.cache_data(show_spinner=False)
def load_from_folder(folder_path: str) -> pd.DataFrame:
    pattern = os.path.join(folder_path, "Sector_*_TomTom_Data*.csv")
    files = sorted(glob.glob(pattern))
    base_names = {os.path.basename(f) for f in files}
    filtered = []
    for f in files:
        bn = os.path.basename(f)
        if re.search(r"\s*\(\d+\)\.csv$", bn):
            clean_bn = re.sub(r"\s*\(\d+\)\.csv$", ".csv", bn)
            if clean_bn in base_names:
                continue
        filtered.append(f)

    if not filtered:
        return pd.DataFrame()

    dfs = [pd.read_csv(f) for f in filtered]
    return preprocess_dataframe(pd.concat(dfs, ignore_index=True))


def load_from_uploads(uploaded_files) -> pd.DataFrame:
    if not uploaded_files:
        return pd.DataFrame()
    dfs = []
    seen = set()
    for uf in uploaded_files:
        clean_name = re.sub(r"\s*\(\d+\)\.csv$", ".csv", uf.name)
        if clean_name in seen:
            continue
        seen.add(clean_name)
        dfs.append(pd.read_csv(uf))
    return preprocess_dataframe(pd.concat(dfs, ignore_index=True))


def estimate_locations(df: pd.DataFrame, sector_choice: str, day_choice: str, hour: int) -> pd.DataFrame:
    """
    Estimates speed, congestion, delay, and confidence for each location at (day_choice, hour).
    Uses exact Day-of-Week median when >= 2 samples exist; otherwise falls back to the
    Weekday/Weekend median for that hour.
    """
    sub = df if sector_choice == "All Sectors" else df[df["Sector"] == sector_choice]
    loc_meta = (
        sub.groupby(["Sector_Num", "Sector", "Location_Name"], as_index=False)
        .agg(
            Latitude=("Latitude", "first"),
            Longitude=("Longitude", "first"),
            FreeFlow_Speed=("FreeFlow_Speed_KMPH", "median"),
        )
        .sort_values(["Sector_Num", "Location_Name"])
    )

    is_specific_day = day_choice in DAY_NAMES
    target_day_type = (
        "Weekend"
        if day_choice in ("Weekend (Sat–Sun)", "Saturday", "Sunday")
        else "Weekday"
    )

    rows = []
    for _, meta in loc_meta.iterrows():
        loc_df = sub[(sub["Sector"] == meta["Sector"]) & (sub["Location_Name"] == meta["Location_Name"])]
        hr_df = loc_df[loc_df["Hour"] == hour]

        if is_specific_day:
            exact_df = hr_df[hr_df["DayName"] == day_choice]
            if len(exact_df) >= 2:
                sample_df = exact_df
                basis = f"Exact ({day_choice})"
            else:
                sample_df = hr_df[hr_df["DayType"] == target_day_type]
                basis = f"Fallback ({target_day_type})"
        else:
            sample_df = hr_df[hr_df["DayType"] == target_day_type]
            basis = target_day_type

        if len(sample_df) == 0:
            sample_df = hr_df
            basis = "Fallback (All Days)"
        if len(sample_df) == 0:
            sample_df = loc_df[loc_df["Hour"].isin([(hour - 1) % 24, (hour + 1) % 24])]
            basis = "Fallback (±1 Hr)"

        n_samples = len(sample_df)
        est_speed = sample_df["Current_Speed_KMPH"].median() if n_samples else np.nan
        est_ff = meta["FreeFlow_Speed"]
        est_cong = sample_df["Congestion_Pct"].median() if n_samples else np.nan
        est_mult = sample_df["Time_Multiplier"].median() if n_samples else np.nan
        est_delay = sample_df["Route_Delay_Sec"].mean() if n_samples else np.nan
        speed_iqr = (
            sample_df["Current_Speed_KMPH"].quantile(0.75) - sample_df["Current_Speed_KMPH"].quantile(0.25)
            if n_samples >= 2
            else np.nan
        )

        status, color = traffic_status(est_cong)
        confidence = "High" if n_samples >= 5 else ("Medium" if n_samples >= 2 else "Low")

        rows.append(
            {
                "Sector_Num": meta["Sector_Num"],
                "Sector": meta["Sector"],
                "Location": meta["Location_Name"],
                "Latitude": meta["Latitude"],
                "Longitude": meta["Longitude"],
                "Est_Speed_KMPH": round(float(est_speed), 1) if pd.notna(est_speed) else np.nan,
                "FreeFlow_KMPH": round(float(est_ff), 1) if pd.notna(est_ff) else np.nan,
                "Est_Congestion_Pct": round(float(est_cong), 1) if pd.notna(est_cong) else np.nan,
                "Time_Multiplier": round(float(est_mult), 2) if pd.notna(est_mult) else np.nan,
                "Avg_Route_Delay_Sec": round(float(est_delay), 1) if pd.notna(est_delay) else 0.0,
                "Speed_Spread_IQR": round(float(speed_iqr), 1) if pd.notna(speed_iqr) else np.nan,
                "Status": status,
                "Color": color,
                "Samples": int(n_samples),
                "Confidence": confidence,
                "Estimation_Basis": basis,
            }
        )

    return pd.DataFrame(rows)


# ---------------- UI LAYOUT ----------------
st.title("🚦 Noida Offline Traffic Condition Estimator")
st.caption("Historical baseline model built from collected TomTom sector datasets (no live internet required).")

with st.sidebar:
    st.header("1. Data Source")
    source_mode = st.radio("Load CSV files from:", ["Local Folder", "Upload CSVs"], horizontal=True)

    if source_mode == "Local Folder":
        folder_path = st.text_input("Folder containing Sector_*_TomTom_Data.csv", value=".")
        raw_df = load_from_folder(folder_path)
    else:
        uploads = st.file_uploader(
            "Upload Sector_*_TomTom_Data.csv files",
            type=["csv"],
            accept_multiple_files=True,
        )
        raw_df = load_from_uploads(uploads)

    if raw_df.empty:
        st.warning("No valid `Sector_*_TomTom_Data.csv` files loaded yet.")
        st.stop()

    exclude_holidays = st.checkbox("Exclude Dec 25 (Holiday dip)", value=False)
    if exclude_holidays:
        raw_df = raw_df[raw_df["Date"] != pd.to_datetime("2026-12-25").date()]

    if raw_df.empty:
        st.warning("No rows left after filtering.")
        st.stop()

    st.divider()
    st.header("2. Estimation Controls")

    sectors_sorted = (
        raw_df[["Sector_Num", "Sector"]]
        .drop_duplicates()
        .sort_values("Sector_Num")["Sector"]
        .tolist()
    )
    sector_choice = st.selectbox("Select Sector", ["All Sectors"] + sectors_sorted)

    day_options = ["Weekday (Mon–Fri)", "Weekend (Sat–Sun)"] + DAY_NAMES
    day_choice = st.selectbox("Select Day Type / Weekday", day_options, index=0)

    hour_choice = st.slider(
        "Select Time of Day (IST)",
        min_value=0,
        max_value=23,
        value=18,
        format="%02d:00",
    )

    st.divider()
    st.markdown(
        f"**Dataset Span:** {raw_df['Timestamp'].min().strftime('%d %b %Y')} → "
        f"{raw_df['Timestamp'].max().strftime('%d %b %Y')}  \n"
        f"**Sectors:** {raw_df['Sector'].nunique()} | "
        f"**Locations:** {raw_df.groupby(['Sector', 'Location_Name']).ngroups} | "
        f"**Rows:** {len(raw_df):,}"
    )

est_df = estimate_locations(raw_df, sector_choice, day_choice, hour_choice)

avg_cong = est_df["Est_Congestion_Pct"].mean()
avg_speed = est_df["Est_Speed_KMPH"].mean()
avg_ff = est_df["FreeFlow_KMPH"].mean()
avg_mult = est_df["Time_Multiplier"].mean()
avg_delay = est_df["Avg_Route_Delay_Sec"].mean()
overall_status, _ = traffic_status(avg_cong)

st.subheader(f"Estimated Conditions: {sector_choice} | {day_choice} at {hour_choice:02d}:00 IST")

c1, c2, c3, c4, c5 = st.columns(5)
c1.metric("Overall Status", overall_status)
c2.metric("Est. Speed", f"{avg_speed:.1f} km/h", delta=f"{avg_speed - avg_ff:.1f} vs free flow")
c3.metric("Est. Congestion", f"{avg_cong:.1f}%")
c4.metric("Travel Time Factor", f"{avg_mult:.2f}x normal")
c5.metric("Avg. Route Delay", f"{avg_delay:.1f} sec")

if day_choice in DAY_NAMES and (est_df["Estimation_Basis"].str.startswith("Fallback")).any():
    st.info(
        f"Note: Some locations have fewer than 2 historical observations specifically on **{day_choice} at {hour_choice:02d}:00**. "
        "Those points automatically fall back to the broader Weekday/Weekend baseline (see the table's `Estimation_Basis` column)."
    )

col_map, col_curve = st.columns([1.2, 1.0])

with col_map:
    st.markdown("#### 🗺️ Estimated Chokepoint Map")
    view_state = pdk.ViewState(
        latitude=float(est_df["Latitude"].mean()),
        longitude=float(est_df["Longitude"].mean()),
        zoom=13.2 if sector_choice != "All Sectors" else 12.2,
        pitch=0,
    )
    layer = pdk.Layer(
        "ScatterplotLayer",
        data=est_df,
        get_position="[Longitude, Latitude]",
        get_fill_color="Color",
        get_radius=85 if sector_choice != "All Sectors" else 110,
        pickable=True,
        stroked=True,
        get_line_color=[30, 41, 59, 180],
        line_width_min_pixels=1,
    )
    tooltip = {
        "html": (
            "<b>{Sector} — {Location}</b><br/>"
            "Status: <b>{Status}</b><br/>"
            "Est. Speed: {Est_Speed_KMPH} km/h (Free Flow: {FreeFlow_KMPH} km/h)<br/>"
            "Congestion: {Est_Congestion_Pct}% | Factor: {Time_Multiplier}x<br/>"
            "Basis: {Estimation_Basis} ({Samples} samples)"
        ),
        "style": {"backgroundColor": "#0f172a", "color": "white", "fontSize": "12px"},
    }
    st.pydeck_chart(pdk.Deck(map_style=None, layers=[layer], initial_view_state=view_state, tooltip=tooltip))
    st.caption("Colors: 🟢 Free Flow (<10%) · 🟡 Light (10–20%) · 🟠 Moderate (20–30%) · 🔴 Heavy/Severe (≥30%)")

with col_curve:
    st.markdown("#### 📈 24-Hour Historical Congestion Curve")
    sub_curve = raw_df if sector_choice == "All Sectors" else raw_df[raw_df["Sector"] == sector_choice]
    curve_pivot = (
        sub_curve.groupby(["Hour", "DayType"])["Congestion_Pct"]
        .mean()
        .unstack("DayType")
        .reindex(range(24))
    )
    st.line_chart(curve_pivot, height=350)
    st.caption(f"Selected hour: **{hour_choice:02d}:00 IST** (Average % speed drop from free flow across {sector_choice}).")

st.markdown("#### 📋 Location-Level Traffic Estimate (Sorted Most to Least Congested)")
display_cols = [
    "Sector",
    "Location",
    "Status",
    "Est_Speed_KMPH",
    "FreeFlow_KMPH",
    "Est_Congestion_Pct",
    "Time_Multiplier",
    "Avg_Route_Delay_Sec",
    "Samples",
    "Confidence",
    "Estimation_Basis",
]
st.dataframe(
    est_df[display_cols].sort_values(["Est_Congestion_Pct", "Avg_Route_Delay_Sec"], ascending=False),
    width="stretch",
    hide_index=True,
)
