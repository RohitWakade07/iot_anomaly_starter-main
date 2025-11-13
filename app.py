import numpy as np
import pandas as pd
import matplotlib.pyplot as plt
from matplotlib.figure import Figure
import streamlit as st
import os
from sklearn.preprocessing import StandardScaler
from sklearn.decomposition import PCA
from sklearn.ensemble import IsolationForest
from sklearn.metrics import (
    classification_report,
    confusion_matrix,
    ConfusionMatrixDisplay,
)
import extra_features as ef


def validate_columns(dataframe: pd.DataFrame) -> tuple[bool, list[str]]:
    required_columns = [
        "timestamp",
        "temperature_c",
        "humidity_pct",
        "pressure_hpa",
        "vibration_g",
    ]
    missing = [col for col in required_columns if col not in dataframe.columns]
    return len(missing) == 0, missing


def engineer_features(dataframe: pd.DataFrame) -> tuple[pd.DataFrame, np.ndarray | None]:
    dataframe = dataframe.copy()
    if not pd.api.types.is_datetime64_any_dtype(dataframe["timestamp"]):
        dataframe["timestamp"] = pd.to_datetime(dataframe["timestamp"], errors="coerce")

    minute_of_day = dataframe["timestamp"].dt.hour * 60 + dataframe["timestamp"].dt.minute

    features = pd.DataFrame({
        "temperature_c": dataframe["temperature_c"].values,
        "humidity_pct": dataframe["humidity_pct"].values,
        "pressure_hpa": dataframe["pressure_hpa"].values,
        "vibration_g": dataframe["vibration_g"].values,
        "minute_of_day": minute_of_day.values,
    })

    # Add extra engineered features from extra_features.py
    features = ef.add_time_features(dataframe, features)
    features = ef.add_rolling_features(dataframe, features, window=5)
    features = ef.add_interaction_features(features)
    features = ef.add_statistical_features(dataframe, features)

    labels = np.array(dataframe["label"].values) if "label" in dataframe.columns else None
    return features, labels


def fit_and_predict(features: pd.DataFrame, labels: np.ndarray | None, contamination: float | None) -> tuple[np.ndarray, np.ndarray, IsolationForest, StandardScaler]:
    scaler = StandardScaler()
    X = scaler.fit_transform(features)

    if contamination is None:
        if labels is not None and np.isfinite(labels).all():
            contam_value = max(1e-3, float(np.mean(labels)))
        else:
            contam_value = 0.05
    else:
        contam_value = contamination

    model = IsolationForest(
        n_estimators=250,
        max_samples="auto",
        contamination=contam_value,
        random_state=42,
        n_jobs=-1,
    )
    model.fit(X)
    pred_raw = model.predict(X)  # 1 normal, -1 anomaly
    pred = np.where(pred_raw == -1, 1, 0)
    return pred, X, model, scaler


def plot_confusion_matrix(labels: np.ndarray, predictions: np.ndarray) -> Figure:
    fig, ax = plt.subplots(figsize=(5, 4))
    ConfusionMatrixDisplay.from_predictions(
        labels,
        predictions,
        display_labels=["Normal", "Anomaly"],
        cmap="Blues",
        colorbar=True,
        ax=ax,
    )
    ax.set_title("Confusion Matrix")
    fig.tight_layout()
    return fig

def plot_pca_scatter(X_scaled: np.ndarray, predictions: np.ndarray) -> Figure:
    pca = PCA(n_components=2, random_state=42)
    X_2d = pca.fit_transform(X_scaled)
    fig, ax = plt.subplots(figsize=(6, 5))
    scatter = ax.scatter(X_2d[:, 0], X_2d[:, 1], s=10, c=predictions, cmap="coolwarm")
    ax.set_title("Device behavior (2D view) — 0=Normal, 1=Anomaly")
    ax.set_xlabel("PC1")
    ax.set_ylabel("PC2")
    fig.colorbar(scatter, ax=ax, label="Prediction")
    fig.tight_layout()
    return fig

# --- NEW: Plotting function for time series ---
def plot_sensor_time_series(dataframe: pd.DataFrame, predictions: np.ndarray, sensor_col: str) -> Figure:
    """Plots a sensor's readings over time, highlighting anomalies."""
    fig, ax = plt.subplots(figsize=(10, 5))
    
    # Get anomaly data
    anomalies = dataframe[predictions == 1]
    
    # Plot all data
    ax.plot(
        dataframe["timestamp"],
        dataframe[sensor_col],
        label=sensor_col,
        color="royalblue",
        linewidth=1,
    )
    
    # Overlay anomalies
    if not anomalies.empty:
        ax.scatter(
            anomalies["timestamp"],
            anomalies[sensor_col],
            color="red",
            label="Anomaly",
            s=25,
            zorder=5, # Ensure dots are on top
        )
    
    ax.set_title(f"'{sensor_col}' over time with anomalies")
    ax.set_xlabel("Timestamp")
    ax.set_ylabel("Reading")
    ax.legend()
    fig.tight_layout()
    return fig

# -------------------- Streamlit Main --------------------
def main() -> None:
    st.set_page_config(page_title="IoT Anomaly Detector", layout="centered")
    
    # --- NEW: Initialize session state ---
    if 'analysis_complete' not in st.session_state:
        st.session_state.analysis_complete = False
    if 'results' not in st.session_state:
        st.session_state.results = {}

    st.title("IoT Anomaly Detector")
    st.write("This tool helps you spot unusual device readings. Upload your CSV or use the sample data, then press Analyze.")

    with st.expander("What does this do?", expanded=True):
        st.markdown(
            "- Uses an unsupervised model (Isolation Forest) to find unusual patterns.\n"
            "- If your data has a `label` column (0=normal, 1=anomaly), you'll also see accuracy metrics.\n"
            "- **New:** A dashboard menu lets you select which charts to view after analysis.\n"
            "- Extra features: Email alerts, anomaly logging, auto-retrain, live dashboard."
        )

    data_source = st.radio("Choose data:", ("Use sample dataset", "Upload my CSV"), index=0)

    uploaded_df: pd.DataFrame | None = None
    if data_source == "Upload my CSV":
        st.info("Required columns: `timestamp`, `temperature_c`, `humidity_pct`, `pressure_hpa`, `vibration_g`. Optional: `label`.")
        file = st.file_uploader("Upload CSV", type=["csv"])
        if file is not None:
            try:
                uploaded_df = pd.read_csv(file)
            except Exception as exc:
                st.error(f"Could not read the CSV file: {exc}")
    else:
        try:
            uploaded_df = pd.read_csv("iot_anomaly_dataset.csv", parse_dates=["timestamp"])
        except Exception as exc:
            st.error("Sample file `iot_anomaly_dataset.csv` not found. Please upload a CSV.")
            uploaded_df = None

    if uploaded_df is None:
        st.stop()

    # --- NEW: Ensure timestamp is datetime for plotting ---
    # Guard against uploaded_df being None so type checkers/static analysis won't try to subscript None
    if uploaded_df is not None and "timestamp" in uploaded_df.columns and not pd.api.types.is_datetime64_any_dtype(uploaded_df["timestamp"]):
        try:
            uploaded_df["timestamp"] = pd.to_datetime(uploaded_df["timestamp"])
        except Exception as e:
            st.warning(f"Could not parse timestamp column: {e}. Time series plots may not work.")

    # Validation
    is_valid, missing = validate_columns(uploaded_df)
    if not is_valid:
        st.error("Your data is missing required columns: " + ", ".join(missing))
        st.stop()

    # Features and labels
    features, labels = engineer_features(uploaded_df)
    default_contam = float(np.mean(labels)) if (labels is not None and len(labels) > 0) else 0.05
    default_contam = min(max(default_contam, 0.001), 0.2)

    with st.sidebar:
        st.header("Settings")
        contam_mode = st.radio(
            "How many anomalies do you expect?",
            ("Auto (estimate from labels if available)", "Manual (choose percentage)"),
            index=0,
        )
        contam = None
        if contam_mode == "Manual (choose percentage)":
            contam = st.slider(
                "Estimated anomaly rate (%)",
                min_value=0.1,
                max_value=20.0,
                value=float(round(default_contam * 100.0, 2)),
                step=0.1,
            ) / 100.0

    if st.button("Analyze"):
        with st.spinner("Running analysis..."):
            pred, X_scaled, model, scaler = fit_and_predict(features, labels, contamination=contam)

            # Log anomalies & send email
            for i, val in enumerate(pred):
                if val == 1:  # anomaly detected
                    ef.log_anomaly_to_csv(features.iloc[i].to_dict(), anomaly_type="IsolationForest")
                    ef.send_email_alert("IoT Anomaly Detected", f"Anomaly detected:\n{features.iloc[i].to_dict()}", "admin@yourcompany.com")

            # Auto retrain if new_data.csv exists
            ef.retrain_model_if_new_data(model_path="model.pkl", new_data_path="new_data.csv")
            
            # --- MODIFIED: Store results in session state ---
            st.session_state.results = {
                "pred": pred,
                "X_scaled": X_scaled,
                "labels": labels,
                "original_df": uploaded_df.copy(), # Store a copy for plotting
                "features": features,
                "num_points": len(pred),
                "num_anomalies": int(pred.sum()),
                "report_str": classification_report(labels, pred, digits=3) if labels is not None else None,
            }
            st.session_state.analysis_complete = True
            st.success("Analysis Complete!")

    # --- NEW: Dashboard Menu Section ---
    # This section only appears *after* the "Analyze" button has been pressed
    if st.session_state.analysis_complete:
        results = st.session_state.results
        
        st.subheader("Results")
        col1, col2 = st.columns(2)
        with col1:
            st.metric("Total readings analyzed", f"{results['num_points']:,}")
        with col2:
            st.metric("Anomalies detected", f"{results['num_anomalies']:,}")

        st.markdown("---")
        st.header("Dashboard Menu")
        st.write("Select a chart or view to display from the analysis.")

        # Define menu options
        plot_options = [
            "Analysis Summary (PCA)",
            "Sensor Data Over Time",
            "Data Preview Table",
        ]
        # Conditionally add the accuracy report if labels exist
        if results["labels"] is not None:
            plot_options.insert(1, "Accuracy Report")

        chart_choice = st.selectbox(
            "Choose a visualization:",
            options=plot_options
        )

        # --- Display content based on menu choice ---
        
        if chart_choice == "Analysis Summary (PCA)":
            st.markdown("### Device Behavior (2D PCA View)")
            pca_fig = plot_pca_scatter(results["X_scaled"], results["pred"])
            st.pyplot(pca_fig)
            st.caption("Each dot is a reading. Color shows the model's prediction (blue=normal, red=anomaly).")

        elif chart_choice == "Accuracy Report" and results["labels"] is not None:
            st.markdown("### Accuracy Report")
            st.text(results["report_str"])
            with open("model_report.txt", "w") as f:
                f.write(results["report_str"])
            
            st.markdown("#### Confusion Matrix")
            cm_fig = plot_confusion_matrix(results["labels"], results["pred"])
            st.pyplot(cm_fig)
            st.caption("Top-left = correct normal; bottom-right = correct anomalies.")

        elif chart_choice == "Sensor Data Over Time":
            st.markdown("### Sensor Data Over Time")
            sensor_list = ["temperature_c", "humidity_pct", "pressure_hpa", "vibration_g"]
            selected_sensor = st.selectbox("Select sensor to plot:", sensor_list)
            
            ts_fig = plot_sensor_time_series(
                results["original_df"], 
                results["pred"], 
                selected_sensor
            )
            st.pyplot(ts_fig)
            st.caption(f"Plot of {selected_sensor}. Red dots indicate detected anomalies.")

        elif chart_choice == "Data Preview Table":
            st.markdown("### Preview Results Table")
            preview = results["original_df"].copy()
            preview["prediction"] = results["pred"]
            st.dataframe(preview.head(50), use_container_width=True)

            # Move download button here
            with st.expander("Download full predictions"):
                csv_bytes = preview.to_csv(index=False).encode("utf-8")
                st.download_button("Download CSV", data=csv_bytes, file_name="anomaly_predictions.csv", mime="text/csv")


if __name__ == "__main__":
    main()