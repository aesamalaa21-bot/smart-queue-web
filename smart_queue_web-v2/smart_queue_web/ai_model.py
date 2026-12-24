import math
import numpy as np

class WaitTimePredictor:
    def __init__(self):
        self.weights = None
        self.mae = None
        self.rmse = None
        self.is_trained = False
        self.train_with_initial_data()

    def _build_features(self, position, active_employees, day_of_week, hour, avg_service_time):
        # [bias, position, inv_employees, peak_hour, day_norm, avg_service_time]
        inv_emp = 1.0 / max(active_employees, 1)
        is_peak = 1.0 if 10 <= hour <= 13 else 0.0
        return np.array([1.0, position, inv_emp, is_peak, day_of_week / 6.0, avg_service_time], dtype=float)

    def train(self, logs):
        """
        logs: list of dicts with keys:
        position, active_employees, day_of_week, hour, avg_service_time, actual_wait
        """
        if len(logs) < 5:
            self.is_trained = False
            return

        X = np.array([
            self._build_features(
                r["position"],
                r["active_employees"],
                r["day_of_week"],
                r["hour"],
                r["avg_service_time"]
            ) for r in logs
        ])
        y = np.array([r["actual_wait"] for r in logs], dtype=float)

        # Ordinary Least Squares via pseudoinverse
        self.weights = np.linalg.pinv(X) @ y
        preds = np.maximum(1.0, X @ self.weights)

        errors = y - preds
        self.mae = round(float(np.mean(np.abs(errors))), 2)
        self.rmse = round(float(np.sqrt(np.mean(errors ** 2))), 2)
        self.is_trained = True

    def train_with_initial_data(self):
        rng = np.random.default_rng(42)
        simulated = []
        for _ in range(120):
            pos = int(rng.integers(1, 15))
            emp = int(rng.integers(1, 4))
            day = int(rng.integers(0, 5))
            hour = int(rng.integers(9, 14))
            avg_t = float(rng.choice([5.0, 7.0, 8.0, 10.0]))
            peak_bonus = 2.5 if 10 <= hour <= 13 else 0.0
            noise = float(rng.normal(0, 1.2))
            actual = max(1.0, (pos * avg_t) / emp + peak_bonus + noise)
            simulated.append({
                "position": pos,
                "active_employees": emp,
                "day_of_week": day,
                "hour": hour,
                "avg_service_time": avg_t,
                "actual_wait": actual,
            })
        self.train(simulated)

    def predict(self, position, active_employees, day_of_week, hour, avg_service_time):
        if position <= 0:
            return 0
        # Fallback estimate if model unavailable
        fallback = round((position * avg_service_time) / max(active_employees, 1))
        if not self.is_trained or self.weights is None:
            return max(1, int(fallback))
        try:
            x = self._build_features(position, active_employees, day_of_week, hour, avg_service_time)
            pred = float(x @ self.weights)
            return max(1, int(round(pred)))
        except Exception:
            return max(1, int(fallback))

predictor = WaitTimePredictor()
