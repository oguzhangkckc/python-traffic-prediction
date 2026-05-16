const ISTANBUL_LAT = 41.0082
const ISTANBUL_LON = 28.9784
const ISTANBUL_TIME_ZONE = 'Europe/Istanbul'
const SUNSET_ZENITH = 90.833

function clamp(value, min, max) {
  return Math.min(Math.max(value, min), max)
}

function degreesToRadians(value) {
  return (value * Math.PI) / 180
}

function radiansToDegrees(value) {
  return (value * 180) / Math.PI
}

function getZonedParts(date, timeZone = ISTANBUL_TIME_ZONE) {
  const parts = new Intl.DateTimeFormat('en-CA', {
    timeZone,
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
    hourCycle: 'h23',
  }).formatToParts(date)

  return Object.fromEntries(
    parts
      .filter(part => part.type !== 'literal')
      .map(part => [part.type, Number(part.value)]),
  )
}

function getTimeZoneOffsetMinutes(date, timeZone = ISTANBUL_TIME_ZONE) {
  const zoned = getZonedParts(date, timeZone)
  const zonedTimeAsUtc = Date.UTC(
    zoned.year,
    zoned.month - 1,
    zoned.day,
    zoned.hour,
    zoned.minute,
    zoned.second,
  )

  return (zonedTimeAsUtc - date.getTime()) / 60000
}

function getDayOfYear(year, month, day) {
  const firstDay = Date.UTC(year, 0, 1)
  const currentDay = Date.UTC(year, month - 1, day)
  return Math.floor((currentDay - firstDay) / 86400000) + 1
}

function formatMinutes(minutes) {
  const rounded = Math.round(minutes)
  const normalized = ((rounded % 1440) + 1440) % 1440
  const hour = String(Math.floor(normalized / 60)).padStart(2, '0')
  const minute = String(normalized % 60).padStart(2, '0')
  return `${hour}:${minute}`
}

function calculateSolarTimes({ year, month, day, utcOffsetMinutes }) {
  const dayOfYear = getDayOfYear(year, month, day)
  const gamma = (2 * Math.PI / 365) * (dayOfYear - 1)
  const equationOfTime = 229.18 * (
    0.000075 +
    0.001868 * Math.cos(gamma) -
    0.032077 * Math.sin(gamma) -
    0.014615 * Math.cos(2 * gamma) -
    0.040849 * Math.sin(2 * gamma)
  )
  const solarDeclination =
    0.006918 -
    0.399912 * Math.cos(gamma) +
    0.070257 * Math.sin(gamma) -
    0.006758 * Math.cos(2 * gamma) +
    0.000907 * Math.sin(2 * gamma) -
    0.002697 * Math.cos(3 * gamma) +
    0.00148 * Math.sin(3 * gamma)

  const latitudeRadians = degreesToRadians(ISTANBUL_LAT)
  const hourAngleArgument =
    Math.cos(degreesToRadians(SUNSET_ZENITH)) / (Math.cos(latitudeRadians) * Math.cos(solarDeclination)) -
    Math.tan(latitudeRadians) * Math.tan(solarDeclination)
  const hourAngle = Math.acos(clamp(hourAngleArgument, -1, 1))
  const hourAngleDegrees = radiansToDegrees(hourAngle)

  const solarNoonLocal = 720 - 4 * ISTANBUL_LON - equationOfTime + utcOffsetMinutes
  return {
    sunriseMinutes: solarNoonLocal - 4 * hourAngleDegrees,
    sunsetMinutes:  solarNoonLocal + 4 * hourAngleDegrees,
  }
}

export function getAutomaticLayerForMode(mode) {
  return mode === 'evening' ? 'dark' : 'standard'
}

export function getIstanbulSunTheme(date = new Date()) {
  const zoned = getZonedParts(date)
  const utcOffsetMinutes = getTimeZoneOffsetMinutes(date)
  const nowMinutes = zoned.hour * 60 + zoned.minute + zoned.second / 60
  const { sunriseMinutes, sunsetMinutes } = calculateSolarTimes({
    year: zoned.year,
    month: zoned.month,
    day: zoned.day,
    utcOffsetMinutes,
  })
  // Karanlık tema: gün doğumundan ÖNCE veya gün batımından SONRA
  const isNight = nowMinutes < sunriseMinutes || nowMinutes >= sunsetMinutes

  return {
    mode: isNight ? 'evening' : 'day',
    label: isNight ? 'Akşam' : 'Gündüz',
    sunriseLabel: formatMinutes(sunriseMinutes),
    sunsetLabel: formatMinutes(sunsetMinutes),
    currentTimeLabel: formatMinutes(nowMinutes),
    isNight,
    isAfterSunset: nowMinutes >= sunsetMinutes,
  }
}
