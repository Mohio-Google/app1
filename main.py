import asyncio
import json
import math
import random
import re
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import quote

from js import AudioContext
from pyscript import document, window
from pyodide.ffi.wrappers import add_event_listener
from pyodide.http import pyfetch

RELAY = "https://news-watcher.publicinfolmao.site/relay"
MAP_FILE = "https://raw.githubusercontent.com/nvkelso/natural-earth-vector/v5.1.2/geojson/ne_50m_admin_0_countries.geojson"

TOPICS = {
    "Military": "military army troops missile drone war defence defense navy strike strikes".split(),
    "Diplomacy": "talks summit treaty diplomat minister president sanctions".split(),
    "Economy": "economy trade tariff tariffs inflation market bank debt".split(),
    "Unrest": "protest protests riot coup election unrest arrest".split(),
    "Energy": "oil gas nuclear energy pipeline power".split(),
}
NOISE_WORDS = "opinion editorial horoscope celebrity football cricket soccer tennis recipe".split()
SMALL_WORDS = "the and for with from that this says said after over into amid new has have will are was its his her their about".split()
BETTER_NAMES = {"Russian Federation": "Russia", "Republic of Korea": "South Korea",
                "Dem. Rep. Korea": "North Korea", "Lao PDR": "Laos", "Brunei Darussalam": "Brunei"}

current_country = ""
mission_country = ""
search_days = 7
articles = []
sound = None
last_gdelt_time = 0
view_x, view_y, view_width = 0, 0, 1000
fingers = {}
drag_distance = 0
map_shapes = {}
recent_searches = {}


def load(name, backup):
    try:
        value = json.loads(window.localStorage.getItem(name))
        if value:
            return value
    except Exception:
        pass
    return backup


def save(name, value):
    window.localStorage.setItem(name, json.dumps(value))


opened_countries = load("seen", [])
chosen_topics = load("picked", [])


def find(element_id):
    return document.getElementById(element_id)


def create(tag, text="", style=""):
    element = document.createElement(tag)
    element.textContent = text
    element.className = style
    return element


def create_link(article):
    link = create("a", article["title"])
    link.href = article["url"]
    link.target = "_blank"
    link.rel = "noopener noreferrer"
    return link


def beep(pitch):
    if sound is None:
        return
    tone = sound.createOscillator()
    tone.frequency.value = pitch
    tone.connect(sound.destination)
    tone.start()
    tone.stop(sound.currentTime + 0.08)


def show_rank():
    total = len(opened_countries)
    rank = "Recruit"
    if total >= 3:
        rank = "Scout"
    if total >= 8:
        rank = "Analyst"
    if total >= 15:
        rank = "Major"
    if total >= 30:
        rank = "Colonel"
    if total >= 60:
        rank = "Marshal"
    find("rank").textContent = f"Rank: {rank}. Files opened: {total}"


async def download(url):
    reply = await asyncio.wait_for(pyfetch(url), 20)
    if not reply.ok:
        raise OSError("request failed")
    return await reply.string()


def new_article(title, url, site, date):
    return {"title": title, "url": url, "site": site, "date": date}


async def read_feed(address, outlet, country=""):
    text = await download(RELAY + "?url=" + quote(address, safe=""))
    results = []
    for item in ET.fromstring(text).iter("item"):
        title = item.findtext("title", "")
        everything = title + " " + item.findtext("description", "")
        if country and not re.search(r"\b" + re.escape(country) + r"\b", everything, re.IGNORECASE):
            continue

        site = outlet
        for part in item:
            if part.tag.lower().endswith("source") and part.text:
                site = part.text

        try:
            date = parsedate_to_datetime(item.findtext("pubDate", ""))
        except (TypeError, ValueError):
            continue
        if date.tzinfo is None:
            date = date.replace(tzinfo=timezone.utc)

        title = title.replace(" - " + site, "")
        results.append(new_article(title, item.findtext("link", ""), site, date))
    return results


async def read_gdelt(country):
    global last_gdelt_time
    my_turn = max(time.time(), last_gdelt_time + 5.5)
    last_gdelt_time = my_turn
    await asyncio.sleep(my_turn - time.time())

    words = quote(f'"{country}" sourcelang:english')
    text = await download("https://api.gdeltproject.org/api/v2/doc/doc?mode=artlist&format=json"
                          f"&maxrecords=60&query={words}&timespan={search_days}d")
    results = []
    for entry in json.loads(text).get("articles", []):
        date = datetime.strptime(entry["seendate"], "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
        results.append(new_article(entry["title"], entry["url"], entry["domain"], date))
    return results


async def read_guardian(country, key):
    text = await download("https://content.guardianapis.com/search?order-by=newest&page-size=40"
                          f"&q={quote(country)}&api-key={quote(key)}")
    results = []
    for entry in json.loads(text)["response"]["results"]:
        date = datetime.fromisoformat(entry["webPublicationDate"].replace("Z", "+00:00"))
        results.append(new_article(entry["webTitle"], entry["webUrl"], "The Guardian", date))
    return results


async def search_all_sources(country):
    word = quote(country)
    sources = {
        "Google News": read_feed(f"https://news.google.com/rss/search?q={word}+when:{search_days}d&hl=en-US&gl=US&ceid=US:en", "Google News"),
        "Bing News": read_feed(f"https://www.bing.com/news/search?q={word}&format=rss", "Bing News"),
        "BBC": read_feed("https://feeds.bbci.co.uk/news/world/rss.xml", "BBC", country),
        "Al Jazeera": read_feed("https://www.aljazeera.com/xml/rss/all.xml", "Al Jazeera", country),
        "UN News": read_feed("https://news.un.org/feed/subscribe/en/news/all/rss.xml", "UN News", country),
        "GDELT": read_gdelt(country),
    }
    for extra in get_watch_words()[:3]:
        query = quote(f"{country} {extra}")
        sources[f"Google News ({extra})"] = read_feed(f"https://news.google.com/rss/search?q={query}+when:{search_days}d&hl=en-US&gl=US&ceid=US:en", "Google News")
        sources[f"Bing News ({extra})"] = read_feed(f"https://www.bing.com/news/search?q={query}&format=rss", "Bing News")
    key = find("key").value.strip()
    if key:
        sources["Guardian"] = read_guardian(country, key)

    answers = await asyncio.gather(*sources.values(), return_exceptions=True)
    names = list(sources.keys())
    found = []
    failed = []
    for number in range(len(names)):
        if isinstance(answers[number], BaseException):
            failed.append(names[number])
        else:
            found.extend(answers[number])
    return remove_duplicates(found), failed


def get_watch_words():
    words = []
    for word in find("watch").value.lower().split(","):
        if word.strip():
            words.append(word.strip())
    return words


def mentions(title, word):
    return re.search(r"\b" + re.escape(word) + r"(s|es)?\b", title.lower()) is not None


def remove_duplicates(article_list):
    seen_stories = set()
    unique = []
    for article in article_list:
        story = (article["title"].lower(), article["site"].lower())
        if story not in seen_stories:
            seen_stories.add(story)
            unique.append(article)
    return unique


def get_words(title):
    return set(re.findall(r"[a-z0-9]+", title.lower()))


def get_key_words(title):
    key_words = set()
    for word in get_words(title):
        if len(word) > 2 and word not in SMALL_WORDS and word not in current_country.lower():
            key_words.add(word)
    return key_words


def is_useful(article):
    oldest_allowed = datetime.now(timezone.utc) - timedelta(days=search_days)
    for word in get_words(article["title"]):
        if word in NOISE_WORDS:
            return False
    return article["date"] >= oldest_allowed and article["url"].startswith("http")


def has_useful(article_list):
    for article in article_list:
        if is_useful(article):
            return True
    return False


def get_date(article):
    return article["date"]


def get_score(event):
    return event["score"]


def group_into_events(article_list):
    events = []
    for article in article_list:
        words = get_key_words(article["title"])
        match = None
        for event in events:
            same = len(words & event["words"])
            if same >= 3 and same / len(words | event["words"]) >= 0.35:
                match = event
                break
        if match:
            match["articles"].append(article)
        else:
            events.append({"words": words, "articles": [article]})
    return events


def score_event(event, watch_words):
    tags = []
    watch_matches = 0
    topic_matches = 0
    for word in watch_words:
        for article in event["articles"]:
            if mentions(article["title"], word):
                tags.append(word)
                watch_matches += 1
                break
    for topic in TOPICS:
        for keyword in TOPICS[topic]:
            if mentions(event["articles"][0]["title"], keyword):
                tags.append(topic)
                if topic in chosen_topics:
                    topic_matches += 1
                break

    sites = set()
    for article in event["articles"]:
        sites.add(article["site"])
    event["outlets"] = len(sites)
    event["tags"] = tags
    event["score"] = (watch_matches, topic_matches, len(sites), event["articles"][0]["date"])


def show_report():
    useful = []
    for article in articles:
        if is_useful(article):
            useful.append(article)
    useful.sort(key=get_date, reverse=True)

    watch_words = get_watch_words()

    events = group_into_events(useful)
    for event in events:
        score_event(event, watch_words)
    events.sort(key=get_score, reverse=True)

    find("results").replaceChildren(create("p", f"{len(events)} events from {len(useful)} reports."))
    for event in events[:40]:
        show_event(event, events)


def show_event(event, events):
    card = create("article")
    label = "Single source"
    if event["outlets"] > 1:
        label = f"{event['outlets']} outlets"
    card.append(create("span", label, "tag"))
    for tag in event["tags"]:
        card.append(create("span", tag, "tag"))

    for article in event["articles"][:4]:
        line = create("p")
        line.append(create_link(article), f" ({article['site']}, {article['date']:%Y-%m-%d})")
        card.append(line)

    button = create("button", "Connect the dots")
    box = create("div", "", "dots")

    def toggle_dots(click):
        if box.isConnected:
            box.remove()
        else:
            fill_dots(box, event, events)
            card.append(box)

    add_event_listener(button, "click", toggle_dots)
    card.append(button)
    find("results").append(card)


def count_words(events):
    counts = {}
    for event in events:
        for word in event["words"]:
            counts[word] = counts.get(word, 0) + 1
    return counts


def get_strength(link):
    return link["strength"]


def best_links(source, events, used, counts, how_many):
    limit = max(3, len(events) * 0.2)
    links = []
    for event in events:
        if event in used:
            continue
        shared = []
        strength = 0
        for word in source["words"] & event["words"]:
            if counts[word] <= limit:
                shared.append(word)
                strength += math.log(len(events) / counts[word])
        if len(shared) >= 2:
            links.append({"event": event, "shared": shared, "source": source, "strength": strength})
    links.sort(key=get_strength, reverse=True)
    return links[:how_many]


def find_links(start, events):
    counts = count_words(events)
    used = [start]
    links = best_links(start, events, used, counts, 5)
    for link in links:
        used.append(link["event"])

    for link in list(links):
        for next_link in best_links(link["event"], events, used, counts, 1):
            used.append(next_link["event"])
            links.append(next_link)
    return links


def get_step_date(step):
    return step["event"]["articles"][0]["date"]


def create_shape(parent, tag, settings, text=""):
    shape = document.createElementNS("http://www.w3.org/2000/svg", tag)
    for name, value in settings.items():
        shape.setAttribute(name, str(value))
    shape.textContent = text
    parent.append(shape)
    return shape


def place_dots(start, links):
    positions = {id(start): (250, 210)}
    direct = [link for link in links if link["source"] is start]
    angles = {}
    for number, link in enumerate(direct):
        angle = 2 * math.pi * number / len(direct) - math.pi / 2
        angles[id(link["event"])] = angle
        positions[id(link["event"])] = (250 + 105 * math.cos(angle), 210 + 105 * math.sin(angle))
    for link in links:
        if link["source"] is not start:
            angle = angles[id(link["source"])] + 0.35
            positions[id(link["event"])] = (250 + 185 * math.cos(angle), 210 + 185 * math.sin(angle))
    return positions


def add_dot(picture, position, number, article, is_start):
    x, y = position
    colour = "#a3241b" if is_start else "#241f16"
    dot = create_shape(picture, "circle", {"cx": x, "cy": y, "r": 15, "fill": colour, "style": "cursor:pointer"})
    create_shape(dot, "title", {}, article["title"])
    create_shape(picture, "text", {"x": x, "y": y + 5, "text-anchor": "middle", "fill": "white",
                                   "style": "pointer-events:none"}, str(number))

    def open_article(click):
        window.open(article["url"], "_blank", "noopener")

    add_event_listener(dot, "click", open_article)


def draw_graph(box, start, links, timeline):
    positions = place_dots(start, links)
    picture = create_shape(box, "svg", {"viewBox": "0 0 500 420", "width": "100%"})

    for link in links:
        x1, y1 = positions[id(link["source"])]
        x2, y2 = positions[id(link["event"])]
        create_shape(picture, "line", {"x1": x1, "y1": y1, "x2": x2, "y2": y2, "stroke": "#a3241b",
                                       "stroke-width": min(len(link["shared"]), 5)})
        create_shape(picture, "text", {"x": (x1 + x2) / 2, "y": (y1 + y2) / 2, "text-anchor": "middle",
                                       "font-size": 11, "fill": "#241f16", "stroke": "#d9cba3",
                                       "stroke-width": 3, "paint-order": "stroke"},
                     ", ".join(link["shared"][:2]))

    for number, step in enumerate(timeline, 1):
        event = step["event"]
        add_dot(picture, positions[id(event)], number, event["articles"][0], event is start)


def fill_dots(box, start, events):
    links = find_links(start, events)
    box.replaceChildren()
    if not links:
        box.append(create("p", "No links found."))
        return

    timeline = [{"event": start, "shared": []}] + links
    timeline.sort(key=get_step_date)
    box.append(create("p", "Red dot: your story. Thicker lines share more words. Tap a dot to read it. "
                           "A line suggests a link but does not prove it."))
    draw_graph(box, start, links, timeline)

    for number, step in enumerate(timeline, 1):
        article = step["event"]["articles"][0]
        line = create("p", f"{number}. {article['date']:%Y-%m-%d} ")
        line.append(create_link(article))
        box.append(line)


def check_mission(country):
    global mission_country
    if not mission_country:
        return
    if country == mission_country:
        find("order").textContent = "Mission accomplished!"
        mission_country = ""
    else:
        find("order").textContent = f"Not {mission_country}. Try again."


async def open_country(country):
    global current_country, search_days, articles
    is_new_country = country != current_country
    current_country = country
    find("title").textContent = country
    find("results").replaceChildren()
    find("status").textContent = "Intercepting transmissions…"
    for name in map_shapes:
        map_shapes[name].classList.toggle("active", name == country)
    beep(440)
    if is_new_country:
        check_mission(country)

    search_name = (country, tuple(get_watch_words()))
    saved = recent_searches.get(search_name)
    if saved and time.time() - saved["time"] < 600:
        search_days = saved["days"]
        found = saved["found"]
        failed = []
    else:
        for days in [7, 30]:
            search_days = days
            found, failed = await search_all_sources(country)
            if country != current_country:
                return
            if has_useful(found):
                break
            find("status").textContent = "Nothing found. Searching 30 days back…"
        if not failed:
            recent_searches[search_name] = {"time": time.time(), "days": search_days, "found": found}
    articles = found

    if has_useful(articles):
        result = "DECLASSIFIED"
        if country not in opened_countries:
            opened_countries.append(country)
            save("seen", opened_countries)
            show_rank()
        if country in map_shapes:
            map_shapes[country].classList.add("seen")
        beep(660)
    else:
        result = "NO SIGNALS"

    message = f"{result}. Last {search_days} days."
    if failed:
        message += " Not reached: " + ", ".join(failed) + "."
    find("status").replaceChildren(create("p", message, "stamp"))
    show_report()


def start_search(country):
    asyncio.ensure_future(open_country(country))


def toggle_sound(event):
    global sound
    if sound is None:
        sound = AudioContext.new()
        find("sound").textContent = "Sound on"
    else:
        sound = None
        find("sound").textContent = "Sound off"
    beep(660)


def new_mission(event):
    global mission_country
    unopened = []
    for name in map_shapes:
        if name not in opened_countries:
            unopened.append(name)
    if unopened:
        mission_country = random.choice(unopened)
        find("order").textContent = "Locate and open: " + mission_country


def show_view():
    global view_x, view_y
    height = view_width * 0.55
    view_x = min(max(view_x, 0), 1000 - view_width)
    view_y = min(max(view_y, 0), 550 - height)
    find("map").setAttribute("viewBox", f"{view_x} {view_y} {view_width} {height}")


def zoom_at(factor, screen_x, screen_y):
    global view_x, view_y, view_width
    box = find("map").getBoundingClientRect()
    across = (screen_x - box.left) / box.width
    down = (screen_y - box.top) / box.height
    new_width = min(max(view_width / factor, 50), 1000)
    view_x += across * (view_width - new_width)
    view_y += down * (view_width - new_width) * 0.55
    view_width = new_width
    show_view()


def move_map(screen_x, screen_y):
    global view_x, view_y
    scale = view_width / find("map").getBoundingClientRect().width
    view_x -= screen_x * scale
    view_y -= screen_y * scale
    show_view()


def mouse_wheel(event):
    event.preventDefault()
    factor = 2 ** (-event.deltaY * 0.002)
    zoom_at(factor, event.clientX, event.clientY)


def pointer_down(event):
    global drag_distance
    if not fingers:
        drag_distance = 0
    fingers[event.pointerId] = (event.clientX, event.clientY)


def middle_and_gap():
    (x1, y1), (x2, y2) = list(fingers.values())[:2]
    return (x1 + x2) / 2, (y1 + y2) / 2, math.hypot(x2 - x1, y2 - y1)


def pointer_move(event):
    global drag_distance
    if event.pointerId not in fingers:
        return
    old_x, old_y = fingers[event.pointerId]
    if len(fingers) == 1:
        fingers[event.pointerId] = (event.clientX, event.clientY)
        drag_distance += abs(event.clientX - old_x) + abs(event.clientY - old_y)
        move_map(event.clientX - old_x, event.clientY - old_y)
    else:
        before_x, before_y, before_gap = middle_and_gap()
        fingers[event.pointerId] = (event.clientX, event.clientY)
        x, y, gap = middle_and_gap()
        drag_distance = 100
        if before_gap > 0 and gap > 0:
            zoom_at(gap / before_gap, x, y)
        move_map(x - before_x, y - before_y)


def pointer_up(event):
    fingers.pop(event.pointerId, None)


def set_up_map_controls():
    world = find("map")
    show_view()
    world.style.touchAction = "none"
    world.style.userSelect = "none"
    world.style.cursor = "grab"
    add_event_listener(world, "wheel", mouse_wheel)
    add_event_listener(world, "pointerdown", pointer_down)
    add_event_listener(world, "pointermove", pointer_move)
    add_event_listener(window, "pointerup", pointer_up)
    add_event_listener(window, "pointercancel", pointer_up)


def search_typed(event):
    typed = find("search").value.strip()
    if not typed:
        return
    for name in map_shapes:
        if name.lower() == typed.lower():
            typed = name
    start_search(typed)


def watch_changed(event):
    save("watch", find("watch").value)
    show_report()


def watch_entered(event):
    if event.key == "Enter" and current_country:
        start_search(current_country)


def key_changed(event):
    save("key", find("key").value)


def add_topic_button(topic):
    button = create("button", topic)
    button.setAttribute("aria-pressed", str(topic in chosen_topics).lower())

    def toggle_topic(click):
        if topic in chosen_topics:
            chosen_topics.remove(topic)
        else:
            chosen_topics.append(topic)
        button.setAttribute("aria-pressed", str(topic in chosen_topics).lower())
        save("picked", chosen_topics)
        show_report()

    add_event_listener(button, "click", toggle_topic)
    find("filters").append(button)


def project(longitude, latitude):
    x_angle = math.radians(longitude)
    y_angle = math.radians(latitude)
    y2 = y_angle ** 2
    y4 = y2 ** 2
    x = x_angle * (0.8707 - 0.131979 * y2 + y4 * (-0.013791 + y4 * (0.003971 * y2 - 0.001529 * y4)))
    y = y_angle * (1.007226 + y2 * (0.015085 + y4 * (-0.044475 + 0.028874 * y2 - 0.005916 * y4)))
    return 500 + 182.8 * x, 275 - 182.8 * (y - 0.175)


def make_outline(geometry):
    polygons = geometry["coordinates"]
    if geometry["type"] == "Polygon":
        polygons = [polygons]
    path = ""
    for polygon in polygons:
        for ring in polygon:
            points = []
            for longitude, latitude in ring:
                x, y = project(longitude, latitude)
                points.append(f"{x:.1f},{y:.1f}")
            path += "M" + "L".join(points) + "Z"
    return path


def add_country(name, geometry):
    svg = "http://www.w3.org/2000/svg"
    shape = document.createElementNS(svg, "path")
    shape.setAttribute("class", "country")
    shape.setAttribute("d", make_outline(geometry))
    if name in opened_countries:
        shape.classList.add("seen")
    label = document.createElementNS(svg, "title")
    shape.append(label)

    def on_hover(event):
        if mission_country:
            label.textContent = "Unidentified"
        else:
            label.textContent = name

    def on_click(event):
        if drag_distance < 8:
            start_search(name)

    add_event_listener(shape, "mouseenter", on_hover)
    add_event_listener(shape, "click", on_click)
    find("map").append(shape)
    map_shapes[name] = shape


async def draw_map():
    try:
        world = json.loads(await download(MAP_FILE))
        for country in world["features"]:
            name = country["properties"]["NAME_LONG"]
            if name != "Antarctica":
                add_country(BETTER_NAMES.get(name, name), country["geometry"])
        for name in sorted(map_shapes):
            option = create("option")
            option.value = name
            find("names").append(option)
        find("order").textContent = "Ready."
    except Exception:
        find("order").textContent = "Map failed to load. The search box still works."


def start():
    show_rank()
    for topic in TOPICS:
        add_topic_button(topic)
    find("watch").value = load("watch", "")
    find("key").value = load("key", "")
    add_event_listener(find("watch"), "input", watch_changed)
    add_event_listener(find("watch"), "keydown", watch_entered)
    add_event_listener(find("key"), "change", key_changed)
    add_event_listener(find("sound"), "click", toggle_sound)
    add_event_listener(find("mission"), "click", new_mission)
    set_up_map_controls()
    add_event_listener(find("search"), "change", search_typed)
    asyncio.ensure_future(draw_map())


start()
