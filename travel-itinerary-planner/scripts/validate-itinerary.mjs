#!/usr/bin/env node
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';

const PLACEHOLDER_NAMES = /^(?:附近|周边)?(?:的)?(?:餐厅|酒店|早餐|午餐|晚餐|自由活动|自由时间|值机|降落|待定)(?:餐厅)?$/u;

function fail(message) {
  throw Object.assign(new Error(message), {code: 'invalid_itinerary'});
}

function isObject(value) {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

function nonEmptyString(value) {
  return typeof value === 'string' && value.trim().length > 0;
}

export function validateItinerary(input) {
  if (!isObject(input)) fail('旅程必须是对象。');
  if (!nonEmptyString(input.title)) fail('旅程标题必填。');
  if (!Array.isArray(input.days) || input.days.length < 1) fail('旅程需包含至少一天。');

  const ids = new Set();
  const activities = [];
  let activityCount = 0;

  for (const [dayIndex, day] of input.days.entries()) {
    if (!isObject(day) || !nonEmptyString(day.id)) fail(`第 ${dayIndex + 1} 天需要稳定 id。`);
    if (ids.has(day.id)) fail(`天次 id 重复：${day.id}。`);
    ids.add(day.id);
    if (!Array.isArray(day.activities) || day.activities.length < 1) fail(`天次 ${day.id} 需要至少一个活动。`);

    for (const [activityIndex, activity] of day.activities.entries()) {
      if (!isObject(activity) || !nonEmptyString(activity.id)) fail(`天次 ${day.id} 第 ${activityIndex + 1} 个活动需要稳定 id。`);
      if (ids.has(activity.id)) fail(`天次或活动 id 重复：${activity.id}。`);
      ids.add(activity.id);
      if (!Number.isInteger(activity.order) || activity.order < 1) fail(`活动 ${activity.id} 的 order 必须是正整数。`);
      if (!nonEmptyString(activity.title)) fail(`活动 ${activity.id} 需要标题。`);
      if (activity.map_role !== 'poi' && activity.map_role !== 'event') fail(`活动 ${activity.id} 的 map_role 必须是 poi 或 event。`);

      if (activity.map_role === 'poi') {
        const name = activity.location?.name;
        if (!nonEmptyString(name) || PLACEHOLDER_NAMES.test(name.trim())) {
          fail(`地点 ${activity.id} 需要明确的 location.name。`);
        }
      }

      activities.push(activity);
      activityCount += 1;
    }
  }

  const activitiesById = new Map(activities.map((activity) => [activity.id, activity]));
  for (const activity of activities) {
    if (activity.location_ref === undefined) continue;
    const target = activitiesById.get(activity.location_ref);
    if (activity.map_role !== 'event' || !target || target.map_role !== 'poi' || target.id === activity.id) {
      fail(`事件 ${activity.id} 的 location_ref 必须引用旅程中已存在的 poi。`);
    }
  }

  return {valid: true, days: input.days.length, activities: activityCount};
}

function argument(name) {
  const index = process.argv.indexOf(name);
  return index < 0 ? undefined : process.argv[index + 1];
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  try {
    const inputPath = argument('--input');
    if (!inputPath) fail('需提供 --input <journey.json>。');
    const result = validateItinerary(JSON.parse(fs.readFileSync(inputPath, 'utf8')));
    console.log(`行程校验通过：${result.days} 天，${result.activities} 个活动。`);
  } catch (error) {
    console.error(error.message);
    process.exitCode = 1;
  }
}
