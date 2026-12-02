"""Read one window from stdin and emit the four predicted hourly closes."""

import json
from pathlib import Path
import sys

import pandas as pd
import torch


def main():
    runtime = Path(__file__).resolve().parent / ".runtime"
    sys.path.insert(0, str(runtime / "kronos-source"))
    from model import Kronos, KronosPredictor, KronosTokenizer

    rows = json.load(sys.stdin)
    frame = pd.DataFrame(rows)
    history = pd.to_datetime(frame.pop("timestamp"), utc=True)
    future = pd.Series(pd.date_range(history.iloc[-1] + pd.Timedelta(hours=1), periods=4, freq="h"))
    torch.set_num_threads(4)
    torch.manual_seed(int(history.iloc[-1].timestamp()))
    tokenizer = KronosTokenizer.from_pretrained("NeoQuasar/Kronos-Tokenizer-base",
                                                cache_dir=runtime / "kronos-models")
    model = Kronos.from_pretrained("NeoQuasar/Kronos-small", cache_dir=runtime / "kronos-models")
    predictor = KronosPredictor(model, tokenizer, device="cpu", max_context=512)
    prediction = predictor.predict(frame, history, future, pred_len=4, sample_count=3, verbose=False)
    closes = [{"timestamp": t.isoformat(), "predicted": float(price)}
              for t, price in prediction["close"].items()]
    print(json.dumps(closes, allow_nan=False))


if __name__ == "__main__":
    main()
