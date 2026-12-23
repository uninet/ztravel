import assert from 'node:assert/strict';
import {validateItinerary} from './validate-itinerary.mjs';

let passed = 0;

function check(name, fn) {
  fn();
  passed += 1;
  console.log(`通过：${name}`);
}

const base = {
  title: '京都两日',
  days: [
    {
      id: 'day-1',
      title: '伏见与河原町',
      activities: [
        {id: 'poi-1', order: 1, time: '09:00', title: '伏见稻荷大社', map_role: 'poi', location: {name: '伏见稻荷大社'}},
        {id: 'event-1', order: 2, time: '11:00', title: '办理入住手续', map_role: 'event', location_ref: 'poi-1'},
      ],
    },
  ],
};

check('合法 poi/event 结构通过', () => {
  const result = validateItinerary(base);
  assert.equal(result.valid, true);
  assert.equal(result.days, 1);
  assert.equal(result.activities, 2);
});

check('重复活动 id 拒绝', () => {
  const invalid = structuredClone(base);
  invalid.days[0].activities[1].id = 'poi-1';
  assert.throws(() => validateItinerary(invalid), /id 重复/);
});

check('天次 id 与活动 id 分命名空间，可同名', () => {
  const valid = structuredClone(base);
  valid.days[0].activities[0].id = 'day-1';
  valid.days[0].activities[1].location_ref = 'day-1';
  assert.equal(validateItinerary(valid).valid, true);
});

check('非法 map_role 拒绝', () => {
  const invalid = structuredClone(base);
  invalid.days[0].activities[0].map_role = 'restaurant';
  assert.throws(() => validateItinerary(invalid), /map_role/);
});

check('未具名地点拒绝', () => {
  const invalid = structuredClone(base);
  invalid.days[0].activities[0].location.name = '附近的餐厅';
  assert.throws(() => validateItinerary(invalid), /明确的 location.name/);
});

check('包含式占位词拒绝（附近口碑餐厅）', () => {
  const invalid = structuredClone(base);
  invalid.days[0].activities[0].location.name = '附近口碑餐厅';
  assert.throws(() => validateItinerary(invalid), /明确的 location.name/);
});

check('悬空事件引用拒绝', () => {
  const invalid = structuredClone(base);
  invalid.days[0].activities[1].location_ref = 'missing';
  assert.throws(() => validateItinerary(invalid), /location_ref/);
});

check('事件缺 location_ref 拒绝', () => {
  const invalid = structuredClone(base);
  delete invalid.days[0].activities[1].location_ref;
  assert.throws(() => validateItinerary(invalid), /必须提供 location_ref/);
});

check('同日 order 重复拒绝', () => {
  const invalid = structuredClone(base);
  invalid.days[0].activities[1].order = 1;
  assert.throws(() => validateItinerary(invalid), /order 重复/);
});

check('事件可引用同日后出现（未按 order 排序）的 poi', () => {
  const valid = structuredClone(base);
  valid.days[0].activities = [
    {id: 'event-1', order: 1, title: '先寄存行李', map_role: 'event', location_ref: 'poi-2'},
    {id: 'poi-1', order: 2, title: '伏见稻荷大社', map_role: 'poi', location: {name: '伏见稻荷大社'}},
    {id: 'poi-2', order: 3, title: '清水寺', map_role: 'poi', location: {name: '清水寺'}},
  ];
  assert.equal(validateItinerary(valid).valid, true);
});

check('事件不能跨天引用 poi', () => {
  const invalid = structuredClone(base);
  invalid.days.push({
    id: 'day-2',
    title: '后续地点',
    activities: [{id: 'poi-2', order: 1, title: '后续地点', map_role: 'poi', location: {name: '清水寺'}}],
  });
  invalid.days[0].activities[1].location_ref = 'poi-2';
  assert.throws(() => validateItinerary(invalid), /同一天内/);
});

check('天数上限拒绝', () => {
  const invalid = {
    title: '超长旅程',
    days: Array.from({length: 31}, (_, index) => ({
      id: `day-${index + 1}`,
      activities: [{id: `poi-${index + 1}`, order: 1, title: '某地', map_role: 'poi', location: {name: `地点${index + 1}`}}],
    })),
  };
  assert.throws(() => validateItinerary(invalid), /天数超过上限/);
});

check('非法时间格式拒绝', () => {
  const invalid = structuredClone(base);
  invalid.days[0].activities[0].time = '25:99';
  assert.throws(() => validateItinerary(invalid), /time 需为/);
});

check('同日时间倒挂拒绝', () => {
  const invalid = structuredClone(base);
  invalid.days[0].activities[1].time = '08:00';
  assert.throws(() => validateItinerary(invalid), /时间倒挂/);
});

console.log(`完成：${passed} 组离线测试通过。`);
