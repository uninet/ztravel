#!/usr/bin/env node
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';

const PLACEHOLDER_NAMES = /^(?:附近|周边)?(?:的)?(?:餐厅|酒店|早餐|午餐|晚餐|自由活动|自由时间|值机|降落|待定)(?:餐厅)?$/u;
const PLACEHOLDER_CONTAINS = /(附近|周边|待定|待确认|未知|某餐厅|某酒店|某景点)/u;
const MAX_DAYS = 30;
const TIME_RE = /^(\d{1,2}):(\d{2})(?:\s*[-–—~至]\s*(\d{1,2}):(\d{2}))?$/u;

function fail(message) {
  throw Object.assign(new Error(message), {code: 'invalid_itinerary'});
}

function isObject(value) {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

function nonEmptyString(value) {
  return typeof value === 'string' && value.trim().length > 0;
}

function isPlaceholderName(name) {
  const trimmed = name.trim();
  return PLACEHOLDER_NAMES.test(trimmed) || PLACEHOLDER_CONTAINS.test(trimmed);
}

function timeToMinutes(value) {
  const match = TIME_RE.exec(String(value).trim());
  if (!match) return null;
  const hours = Number(match[1]);
  const minutes = Number(match[2]);
  if (hours > 23 || minutes > 59) return null;
  if (match[3] !== undefined) {
    const endHours = Number(match[3]);
    const endMinutes = Number(match[4]);
    if (endHours > 23 || endMinutes > 59) return null;
    if (endHours * 60 + endMinutes < hours * 60 + minutes) return null;
  }
  return hours * 60 + minutes;
}

export function validateItinerary(input) {
  if (!isObject(input)) fail('旅程必须是对象。');
  if (!nonEmptyString(input.title)) fail('旅程标题必填。');
  if (!Array.isArray(input.days) || input.days.length < 1) fail('旅程需包含至少一天。');
  if (input.days.length > MAX_DAYS) fail(`旅程天数超过上限 ${MAX_DAYS} 天。`);

  const dayIds = new Set();
  const activityIds = new Set();
  const activitiesByDay = new Map();
  let activityCount = 0;

  for (const [dayIndex, day] of input.days.entries()) {
    if (!isObject(day) || !nonEmptyString(day.id)) fail(`第 ${dayIndex + 1} 天需要稳定 id。`);
    if (dayIds.has(day.id)) fail(`天次 id 重复：${day.id}。`);
    dayIds.add(day.id);
    if (!Array.isArray(day.activities) || day.activities.length < 1) fail(`天次 ${day.id} 需要至少一个活动。`);

    const orders = new Set();
    const times = [];
    for (const [activityIndex, activity] of day.activities.entries()) {
      if (!isObject(activity) || !nonEmptyString(activity.id)) fail(`天次 ${day.id} 第 ${activityIndex + 1} 个活动需要稳定 id。`);
      if (activityIds.has(activity.id)) fail(`活动 id 重复：${activity.id}。`);
      activityIds.add(activity.id);
      if (!Number.isInteger(activity.order) || activity.order < 1) fail(`活动 ${activity.id} 的 order 必须是正整数。`);
      if (orders.has(activity.order)) fail(`天次 ${day.id} 内 order 重复：${activity.order}。`);
      orders.add(activity.order);
      if (!nonEmptyString(activity.title)) fail(`活动 ${activity.id} 需要标题。`);
      if (activity.map_role !== 'poi' && activity.map_role !== 'event') fail(`活动 ${activity.id} 的 map_role 必须是 poi 或 event。`);

      if (activity.map_role === 'poi') {
        const name = activity.location?.name;
        if (!nonEmptyString(name) || isPlaceholderName(name)) {
          fail(`地点 ${activity.id} 需要明确的 location.name。`);
        }
      }

      if (activity.time !== undefined && activity.time !== null && activity.time !== '') {
        const minutes = timeToMinutes(activity.time);
        if (minutes === null) fail(`活动 ${activity.id} 的 time 需为 HH:MM 或 HH:MM-HH:MM。`);
        times.push({id: activity.id, minutes});
      }

      activityCount += 1;
    }

    for (let i = 1; i < times.length; i += 1) {
      if (times[i].minutes < times[i - 1].minutes) {
        fail(`活动 ${times[i].id} 的时间早于同日前一活动，时间倒挂。`);
      }
    }

    activitiesByDay.set(day.id, day.activities);
  }

  for (const day of input.days) {
    const sameDay = activitiesByDay.get(day.id) || [];
    for (const activity of day.activities) {
      if (activity.map_role === 'event' && activity.location_ref === undefined) {
        fail(`事件 ${activity.id} 必须提供 location_ref 指向同日 poi。`);
      }
      if (activity.location_ref === undefined) continue;
      const target = sameDay.find((item) => item.id === activity.location_ref);
      if (activity.map_role !== 'event' || !target || target.map_role !== 'poi' || target.id === activity.id) {
        fail(`事件 ${activity.id} 的 location_ref 必须引用同一天内已存在的 poi。`);
      }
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
