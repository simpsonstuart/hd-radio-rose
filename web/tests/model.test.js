import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { compile } from '@vue/compiler-dom';
import SameAlerts from '../alerts.js';

test('SAME banner and county selector template compiles', () => {
  const errors = [];
  compile(SameAlerts.template, { onError: e => errors.push(e.message) });
  assert.deepEqual(errors, []);
});
import { tabs, layoutRead, groupPlays, media, recordingUrl, formatFrequency, fmChannel, digitalLocked, hdAvailable, receiverStatus, stepManualGain, nowPlaying } from '../model.js';

test('manual gain arrows move between tuner steps and respect endpoints', () => {
  const rtl = { primary_gain_steps_tenths: [0, 166, 197, 207, 496] };
  assert.equal(stepManualGain(19.7, 1, rtl), 20.7);
  assert.equal(stepManualGain(19.7, -1, rtl), 16.6);
  assert.equal(stepManualGain(19.8, -1, rtl), 19.7);
  assert.equal(stepManualGain(49.6, 1, rtl), 49.6);
  assert.equal(stepManualGain(0, -1, rtl), 0);

  const stepped = { primary_gain_min: 0, primary_gain_max: 5, primary_gain_step: 2 };
  assert.equal(stepManualGain(4, 1, stepped), 5);
  assert.equal(stepManualGain(5, -1, stepped), 4);
  assert.equal(stepManualGain(19.7, 1, {}), 20.7);
});

test('FM input accepts channel grid and formats receiver float noise', () => {
  assert.equal(formatFrequency(Math.fround(99.1)), '99.1');
  for (const value of [87.9, 99.1, 107.9]) assert.equal(fmChannel(value), value);
  for (const value of ['', 99, 99.2, 99.15, 87.7, 108.1, NaN]) assert.throws(() => fmChannel(value));
});
test('HD controls follow lock and advertised services, not selected program', () => {
  const state = { streaming: true, synced: false, selected: 0, config: {}, station: { programs: [{}, {}, null] }, status: 'tuned to 99.1 MHz (HD1)' };
  assert.equal(hdAvailable(state, 0), false);
  assert.equal(receiverStatus(state), 'tuned to 99.1 MHz');
  state.synced = true;
  assert.equal(digitalLocked(state), true);
  assert.equal(hdAvailable(state, 0), true);
  assert.equal(hdAvailable(state, 1), true);
  assert.equal(hdAvailable(state, 2), false);
  for (const change of [{streaming:false}, {retuning:true}, {synced:false}, {config:{analog_fallback_mode:'analog_only'}}])
    assert.equal(hdAvailable({...state,...change}, 0), false);
});

test('native interface template compiles', () => {
  const source = readFileSync(new URL('../main.js', import.meta.url), 'utf8');
  const template = source.slice(source.indexOf('template: `') + 11, source.lastIndexOf('`\n}'));
  const errors = [];
  compile(template, { onError: e => errors.push(e.message) });
  assert.deepEqual(errors, []);
});

test('FM metadata follows HD lock and uses RDS for the analog program', () => {
  const state = {
    band: 'fm', streaming: true, synced: true, selected: 0,
    config: { analog_fallback_mode: 'digital_only', analog_fallback_rds_enabled: true },
    station: { call_sign: 'WTEST-HD', rds_program_service: 'WTEST', rds_radiotext: 'Analog track' },
    programs: [
      { title: 'Digital track', artist: 'HD artist', cover: '/cover.png', logo: '/logo.png', fresh: true },
      { title: '', logo: '/hd2.png', fresh: false },
    ],
  };
  assert.equal(nowPlaying(state).title, 'Digital track');
  assert.equal(nowPlaying(state).cover, '/cover.png');
  const stale = { ...state, programs: [{ ...state.programs[0], fresh: false }] };
  assert.equal(nowPlaying(stale).title, 'Analog track');
  assert.equal(nowPlaying(stale).artist, undefined);
  assert.equal(nowPlaying({ ...state, speaker: 1 }).title, '');
  const faded = nowPlaying({ ...state, synced: false, speaker: 1, stale: true });
  assert.equal(faded.title, 'Analog track');
  assert.equal(faded.stationName, 'WTEST');
  assert.equal(faded.logo, '/logo.png');
  assert.equal(faded.cover, undefined);
  assert.equal(faded.stale, undefined);
  assert.equal(nowPlaying({ ...state, band: 'am', synced: false }).title, undefined);
  assert.deepEqual(nowPlaying({ ...state, retuning: true }), {});
  const disabled = { ...state, config: { analog_fallback_rds_enabled: false }, synced: false };
  assert.equal(nowPlaying(disabled).title, undefined);
});

test('layout tolerates corrupt, duplicate or missing sections', () => {
  for (const value of ['bad json', 'null', '["Listen","Listen"]', '[]']) {
    assert.deepEqual(layoutRead({ getItem: () => value }), tabs);
  }
  assert.deepEqual(layoutRead({ getItem: () => JSON.stringify([...tabs].reverse()) }), [...tabs].reverse());
});
test('history groups by title and artist and orders by play count', () => {
  const rows = groupPlays([{title:'A',artist:'X',ts_millis:1},{title:'A',artist:'X',ts_millis:3},{title:'A',artist:'Y',ts_millis:2}]);
  assert.equal(rows.length, 2); assert.equal(rows[0].count, 2); assert.equal(rows[0].ts_millis, 3);
});
test('broadcast paths are encoded rather than interpreted as URLs', () => {
  assert.equal(media('a&b.png'), '/api/media?path=a%26b.png');
  assert.equal(media(null), '');
  assert.equal(recordingUrl('Station/A.opus'), '/api/recording?name=Station%2FA.opus');
});


test('AM entry uses kHz and preserves distinct adjacent channels', async () => {
  const {parseAmFrequency, formatFrequency} = await import('../model.js');
  for (let khz=530; khz<=1700; khz+=10) {
    assert.equal(parseAmFrequency(String(khz)),khz);
    assert.equal(formatFrequency(khz/1000,'am'),String(khz));
  }
  for (const value of ['1.0','529','1701','531','1000.5','NaN','Infinity',''])
    assert.throws(() => parseAmFrequency(value));
  assert.equal(formatFrequency(1.00999999,'am'),'1010');
  assert.equal(digitalLocked({band:'am',streaming:true,synced:true}),true);
});


test('source manager template compiles', () => {
  const source = readFileSync(new URL('../sources.js', import.meta.url), 'utf8');
  const template = source.slice(source.indexOf('template: `') + 11, source.lastIndexOf('`'));
  const errors = [];
  compile(template, { onError: e => errors.push(e.message) });
  assert.deepEqual(errors, []);
});

test('receiver URLs scope commands, audio and downloads independently', async () => {
  const {receiverUrl} = await import('../model.js');
  for (const path of ['/api/state','/api/command','/api/alerts','/api/log.csv','/audio.mp3?t=1']) {
    assert.equal(receiverUrl(path,'default'),path);
    assert.equal(receiverUrl(path,'roof'),'/api/receivers/roof'+path);
  }
});


test('television workspace template compiles', () => {
  const source = readFileSync(new URL('../television.js', import.meta.url), 'utf8');
  const template = source.slice(source.indexOf('template: `') + 11, source.lastIndexOf('`'));
  const errors = [];
  compile(template, {onError:e=>errors.push(e.message)});
  assert.deepEqual(errors,[]);
});
