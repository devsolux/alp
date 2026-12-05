import { describe, expect, it } from 'vitest';
import { powerChartSummary } from './EnergyDashboard';

describe('power chart summary', () => {
  it('describes the range, average, peak and latest reading in watts', () => {
    expect(
      powerChartSummary([
        { time: '10:00:00', power: 10 },
        { time: '10:00:05', power: 30 },
        { time: '10:00:10', power: 20 },
      ]),
    ).toBe('3 readings from 10:00:00 to 10:00:10. Average 20.0 watts, peak 30.0 watts, latest 20.0 watts.');
  });

  it('says so when there are no readings', () => {
    expect(powerChartSummary([])).toBe('No power readings yet.');
  });
});
