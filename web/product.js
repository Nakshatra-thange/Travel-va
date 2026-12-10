const NS = 'http://www.w3.org/2000/svg';
const DISPLAY_ZONE = 'Asia/Kolkata';
const dateKey = new Intl.DateTimeFormat('en-CA', {
  year: 'numeric', month: '2-digit', day: '2-digit', timeZone: DISPLAY_ZONE,
});
const clock = new Intl.DateTimeFormat('en-GB', {
  hour: '2-digit', minute: '2-digit', hourCycle: 'h23', timeZone: DISPLAY_ZONE,
});
const dateLabel = new Intl.DateTimeFormat('en-IN', {
  weekday: 'short', month: 'short', day: 'numeric', timeZone: DISPLAY_ZONE,
});
const exactTime = new Intl.DateTimeFormat('en-IN', {
  dateStyle: 'medium', timeStyle: 'short', hourCycle: 'h23', timeZone: DISPLAY_ZONE,
});

const classNames = {
  '3ac': 'AC 3 Tier (3A)', '3A': 'AC 3 Tier (3A)', '2ac': 'AC 2 Tier (2A)',
  '2A': 'AC 2 Tier (2A)', '1A': 'First AC (1A)', 'SL': 'Sleeper (SL)', sleeper: 'Sleeper (SL)',
  'CC': 'AC Chair Car (CC)', '2S': 'Second Sitting (2S)', economy: 'Economy', business: 'Business',
};
const stations = {
  PA: 'Pune Junction', PUNE: 'Pune Junction', BPL: 'Bhopal Junction', MMCT: 'Mumbai Central',
  NDLS: 'New Delhi', DR: 'Dadar Central', DDR: 'Dadar Western', CSMT: 'Chhatrapati Shivaji Maharaj Terminus', RKMP: 'Rani Kamlapati',
};
const airports = {PNQ: 'Pune', BHO: 'Bhopal', BOM: 'Mumbai', DEL: 'Delhi', IDR: 'Indore'};
const providers = {
  simulated: 'Simulated inventory',
  flight_tracking: 'Real-time flight information · Aviationstack',
  flight_schedule: 'Published flight schedule · Aviationstack',
  rail_schedule: 'Railway schedule · RailRadar',
};

export function providerAttribution(source) {
  return providers[source?.data_type] ?? '';
}

export function publicCode(id) {
  if (id === 'rail:PA' || id === 'PA') return 'PUNE';
  return id?.split(':').at(-1) ?? '';
}

export function duration(minutes) {
  if (!Number.isInteger(minutes) || minutes <= 0) return '';
  const hours = Math.floor(minutes / 60);
  return [hours && `${hours}h`, (minutes % 60) && `${minutes % 60}m`].filter(Boolean).join(' ');
}

export function travelClass(value) {
  return classNames[value] ?? '';
}

export const travellerCount = count => `${count} ${count === 1 ? 'traveller' : 'travellers'}`;
export const inr = paise => new Intl.NumberFormat('en-IN', {
  style: 'currency', currency: 'INR', minimumFractionDigits: paise % 100 ? 2 : 0,
  maximumFractionDigits: 2,
}).format(paise / 100);

export function overnight(departure, arrival) {
  if (!departure || !arrival) return 0;
  const a = Date.parse(dateKey.format(new Date(departure)));
  const b = Date.parse(dateKey.format(new Date(arrival)));
  return Math.max(0, Math.round((b-a) / 86400000));
}

function node(tag, className, value) {
  const el = document.createElement(tag);
  if (className) el.className = className;
  if (value) el.textContent = value;
  return el;
}

export function icon(name) {
  const svg = document.createElementNS(NS, 'svg');
  const use = document.createElementNS(NS, 'use');
  svg.setAttribute('aria-hidden', 'true');
  use.setAttribute('href', '/travel-icons.svg#' + name);
  svg.append(use);
  return svg;
}

function stopLabel(row, side, rail) {
  const code = publicCode(row[side + '_code'] || row[side]);
  const name = rail ? stations[code] || row[side + '_name']
    : row[side + '_city'] || airports[code] || row[side + '_name'];
  return {code, name};
}

export function renderJourney(container, travel) {
  const slots = travel?.validated_slots ?? {};
  const cities = travel?.journey_cities ?? travel?.canonical_names ?? {};
  const ready = cities.origin || cities.destination;
  container.hidden = !ready;
  container.replaceChildren();
  if (!ready) return;
  const rail = travel.dialogue_state?.mode === 'rail';
  const path = node('div', 'journey-path');
  path.append(node('strong', '', cities.origin || 'Origin'), icon('arrow'),
              node('strong', '', cities.destination || 'Destination'));
  const fields = node('ul', 'journey-tags');
  const date = slots.travel_date ? dateLabel.format(new Date(slots.travel_date + 'T12:00:00+05:30')) : '';
  const chips = [rail ? 'Train' : 'Flight', date, travellerCount(slots.passengers ?? 1),
    travelClass(slots.travel_class),
    slots.budget_paise ? `${inr(slots.budget_paise)} ${slots.budget_per_person ? 'per traveller' : 'total'}` : '',
    slots.departure_time ? [slots.departure_relation === 'after' ? 'After' : slots.departure_relation === 'before' ? 'Before' : '',
      slots.departure_time[0].toUpperCase() + slots.departure_time.slice(1), 'departure'].filter(Boolean).join(' ') : '',
  ];
  for (const chip of chips.filter(Boolean)) fields.append(node('li', '', chip));
  container.append(path, fields);
  return true;
}

function renderCard(row, source, rail, sharedDate) {
  const a = stopLabel(row, 'origin', rail);
  const b = stopLabel(row, 'destination', rail);
  const card = node('article', rail ? 'result-card result-rail' : 'result-card result-air');
  const top = node('header', 'result-top');
  const art = node('span', 'vehicle-icon');
  art.append(icon(rail ? 'coach' : 'airplane'));
  const identity = node('div', 'result-identity');
  const shownService = source?.data_type !== 'simulated' || rail;
  identity.append(node('h4', '', row.name || (rail ? 'Train service' : 'Flight service')));
  const cabin = travelClass(row.confirmed_class ?? row.requested_class ?? row.travel_class);
  const classLabel = cabin && (row.requested_class && !row.confirmed_class ? cabin + ' requested' : cabin);
  identity.append(node('p', 'quiet', [shownService && row.service_number, classLabel].filter(Boolean).join(' · ')));
  top.append(art, identity);
  if (row.status) top.append(node('span', 'result-status', row.status.replaceAll('_', ' ')));
  card.append(top);

  const timeline = node('div', 'result-timeline');
  function endpoint(stop, when, arr) {
    const item = node('div', arr ? 'result-stop arrival' : 'result-stop');
    const time = when ? clock.format(new Date(when)) : arr && row.arrival_local_time;
    const whenLine = node('div', 'result-time-line');
    const timeLabel = node(when ? 'time' : 'span', 'result-time', time || '—');
    if (when) timeLabel.dateTime = when;
    whenLine.append(timeLabel);
    const days = arr ? overnight(row.departure, row.arrival) : 0;
    if (days) whenLine.append(node('span', 'next-day', `+${days} ${days === 1 ? 'day' : 'days'}`));
    item.append(whenLine, node('strong', 'stop-code', stop.code), node('span', 'quiet stop-name', stop.name));
    return item;
  }
  const middle = node('div', 'result-route');
  const day = row.departure && !sharedDate ? dateLabel.format(new Date(row.departure)) : '';
  const line = node('div', 'route-line');
  line.append(node('i'), icon(rail ? 'rail-route' : 'plane-route'), node('i'));
  const stops = Number.isInteger(row.stops) ? (row.stops ? `${row.stops} ${row.stops === 1 ? 'stop' : 'stops'}` : 'Nonstop') : '';
  middle.append(node('span', 'route-duration', duration(row.duration_minutes)), line,
    node('span', 'quiet', [stops, day].filter(Boolean).join(' · ')));
  timeline.append(endpoint(a, row.departure, false), middle, endpoint(b, row.arrival, true));
  card.append(timeline);

  const foot = node('footer', 'result-foot');
  const price = node('div', 'result-price');
  const total = row.total_fare_paise ?? row.fare_paise;
  price.append(node(total ? 'strong' : 'span', total ? '' : 'quiet', total ? inr(total) + ' total' : 'Fare unavailable'));
  const perTraveller = row.fare_per_person_paise ?? (source?.data_type === 'simulated' && row.passengers > 1
    && total % row.passengers === 0 ? total / row.passengers : null);
  if (perTraveller) price.append(node('small', '', inr(perTraveller) + ' per traveller'));
  const attribution = node('small', 'quiet', providerAttribution(source));
  const meta = node('div', 'result-meta');
  if (row.passengers) meta.append(node('span', '', travellerCount(row.passengers)));
  meta.append(attribution);
  foot.append(price, meta);
  card.append(foot);

  const details = node('details', 'result-details');
  details.append(node('summary', '', 'Details'));
  const fields = [
    row.seats_available != null && source?.data_type === 'simulated' && `${row.seats_available} simulated seats`,
    row.departure && 'Scheduled departure · ' + exactTime.format(new Date(row.departure)) + ' IST',
    row.arrival && 'Scheduled arrival · ' + exactTime.format(new Date(row.arrival)) + ' IST',
    !row.arrival && row.arrival_local_time && 'Scheduled arrival · ' + row.arrival_local_time + ' local time, date unavailable',
    row.actual_departure && 'Actual departure · ' + exactTime.format(new Date(row.actual_departure)) + ' IST',
    row.actual_arrival && 'Actual arrival · ' + exactTime.format(new Date(row.actual_arrival)) + ' IST',
    row.requested_class && 'Seat availability unverified.',
    source?.retrieved_at && 'Retrieved · ' + exactTime.format(new Date(source.retrieved_at)) + ' IST',
    source?.coverage_limited && 'The results cover part of the provider data.',
  ];
  for (const field of fields.filter(Boolean)) details.append(node('p', 'quiet', field));
  card.append(details);
  return card;
}

export function resultGroup(cards, source, current, leg = '') {
  const rail = cards[0].origin.startsWith('rail:');
  const left = stopLabel(cards[0], 'origin', rail);
  const right = stopLabel(cards[0], 'destination', rail);
  const groups = cards.map(card => card.departure ? dateKey.format(new Date(card.departure)) : '');
  const sharedDate = groups[0] && groups.every(day => day === groups[0]);
  const group = node(current ? 'section' : 'details', 'result-group' + (current ? '' : ' historical'));
  const count = `${cards.length} ${rail ? 'train' : 'flight'}${cards.length === 1 ? '' : 's'}`;
  const title = [leg, `${left.name || left.code} to ${right.name || right.code}`, count,
    sharedDate && dateLabel.format(new Date(cards[0].departure))].filter(Boolean).join(' · ');
  group.append(node(current ? 'h3' : 'summary', 'result-title', current ? title : 'Earlier search · ' + title));
  for (const row of cards.slice(0, 3)) group.append(renderCard(row, source, rail, sharedDate));
  if (cards.length > 3) {
    const more = node('details', 'more-results');
    more.append(node('summary', '', `Show ${cards.length - 3} more ${rail ? 'trains' : 'flights'}`));
    for (const row of cards.slice(3)) more.append(renderCard(row, source, rail, sharedDate));
    group.append(more);
  }
  return group;
}
