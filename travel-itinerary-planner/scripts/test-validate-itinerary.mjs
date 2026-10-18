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
        {id: 'poi-1', order: 1, title: '伏见稻荷大社', map_role: 'poi', location: {name: '伏见稻荷大社'}},
        {id: 'event-1', order: 2, title: '办理入住手续', map_role: 'event', location_ref: 'poi-1'},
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

check('重复 id 拒绝', () => {
  const invalid = structuredClone(base);
  invalid.days[0].activities[1].id = 'poi-1';
  assert.throws(() => validateItinerary(invalid), /id 重复/);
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

check('悬空事件引用拒绝', () => {
  const invalid = structuredClone(base);
  invalid.days[0].activities[1].location_ref = 'missing';
  assert.throws(() => validateItinerary(invalid), /location_ref/);
});

check('事件可前向引用后续 poi', () => {
  const valid = structuredClone(base);
  valid.days.push({
    id: 'day-2',
    title: '后续地点',
    activities: [{id: 'poi-2', order: 1, title: '后续地点', map_role: 'poi', location: {name: '清水寺'}}],
  });
  valid.days[0].activities[1].location_ref = 'poi-2';
  assert.deepEqual(validateItinerary(valid), {valid: true, days: 2, activities: 3});
});

console.log(`完成：${passed} 组离线测试通过。`);
