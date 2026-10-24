// ATAS X indicator: writes every finished bar's footprint to CSV (owner 2026-10-24, "ATAS export indicator for ES NQ").
// Add it to an ES / NQ chart (any timeframe; 5-min matches backtest/footprint_study.py).  On load it writes all bars
// ATAS has (dxFeed delayed: about 30 days with full volume), then appends each bar as it closes.
// Two files per chart in OutputFolder:
//   <instrument>_<timeframe>_<start>_bars.csv    time_utc,last_time_utc,open,high,low,close,volume,buy,sell,delta,
//                                                max_delta,min_delta,trades
//   <instrument>_<timeframe>_<start>_levels.csv  time_utc,price,buy,sell,volume,trades
// buy = volume traded at the ask (aggressive buyers), sell = at the bid.  Files are new for each (re)load, so the
// Python side de-duplicates by bar time.
using System;
using System.ComponentModel;
using System.ComponentModel.DataAnnotations;
using System.Globalization;
using System.IO;
using System.Linq;
using ATAS.Indicators;

namespace GoldAi.AtasExport
{
    [DisplayName("Footprint CSV Export")]
    public class FootprintCsvExport : Indicator
    {
        private static readonly CultureInfo Inv = CultureInfo.InvariantCulture;
        private StreamWriter _bars;
        private StreamWriter _levels;
        private int _lastWritten = -1;

        [Display(Name = "Output folder", GroupName = "Export")]
        public string OutputFolder { get; set; } =
            Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.MyDocuments), "ATAS_footprint_export");

        [Display(Name = "Write price levels", GroupName = "Export")]
        public bool WriteLevels { get; set; } = true;

        public FootprintCsvExport() : base(true)
        {
            DenyToChangePanel = true;
            DataSeries[0].IsHidden = true;
        }

        protected override void OnRecalculate()
        {
            CloseFiles();
            _lastWritten = -1;
        }

        protected override void OnCalculate(int bar, decimal value)
        {
            // the newest bar is still forming: write every bar before it, once
            for (var b = _lastWritten + 1; b < CurrentBar - 1 && b <= bar; b++)
                WriteBar(b);
        }

        protected override void OnFinishRecalculate()
        {
            _bars?.Flush();
            _levels?.Flush();
        }

        protected override void OnDispose()
        {
            CloseFiles();
        }

        private void Open()
        {
            Directory.CreateDirectory(OutputFolder);
            var inst = Safe(InstrumentInfo?.Instrument ?? "unknown");
            var tf = Safe(ChartInfo?.TimeFrame?.ToString() ?? "tf");
            var stem = Path.Combine(OutputFolder, $"{inst}_{tf}_{DateTime.UtcNow:yyyyMMdd_HHmmss}");
            _bars = new StreamWriter(stem + "_bars.csv", false);
            _bars.WriteLine("time_utc,last_time_utc,open,high,low,close,volume,buy,sell,delta,max_delta,min_delta,trades");
            if (WriteLevels)
            {
                _levels = new StreamWriter(stem + "_levels.csv", false);
                _levels.WriteLine("time_utc,price,buy,sell,volume,trades");
            }
        }

        private void WriteBar(int bar)
        {
            if (_bars == null)
                Open();
            var c = GetCandle(bar);
            var t = c.Time.ToString("yyyy-MM-dd HH:mm:ss", Inv);
            _bars.WriteLine(string.Join(",", t, c.LastTime.ToString("yyyy-MM-dd HH:mm:ss.fff", Inv),
                N(c.Open), N(c.High), N(c.Low), N(c.Close), N(c.Volume), N(c.Ask), N(c.Bid), N(c.Delta),
                N(c.MaxDelta), N(c.MinDelta), N(c.Ticks)));
            if (_levels != null)
            {
                foreach (var p in c.GetAllPriceLevels().OrderBy(x => x.Price))
                    _levels.WriteLine(string.Join(",", t, N(p.Price), N(p.Ask), N(p.Bid), N(p.Volume), N(p.Ticks)));
            }
            _lastWritten = bar;
            if (bar % 200 == 0)
            {
                _bars.Flush();
                _levels?.Flush();
            }
        }

        private void CloseFiles()
        {
            _bars?.Dispose();
            _levels?.Dispose();
            _bars = null;
            _levels = null;
        }

        private static string N(object v) => Convert.ToString(v, Inv);

        private static string Safe(string s) => string.Concat(s.Select(ch => Path.GetInvalidFileNameChars().Contains(ch) ? '_' : ch));
    }
}
