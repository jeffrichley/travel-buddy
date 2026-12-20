# Cruise

A personal researcher over vacationstogo.com cruise deals: saved searches, watches that alert, and graphs of prices and trips.

## Language

**Search**:
A saved query over cruise deals, run on demand, with no condition and no alert.
_Avoid_: query, filter

**Watch**:
A **Search** plus one or more conditions, checked against each matching **Sailing** each time the researcher looks; its history is its **Firings**.
_Avoid_: alert, monitor, tracker

**Paused**:
A **Search**, **Watch** or saved **Journey** kept but not run until resumed; resuming starts it fresh, as if run for the first time.
_Avoid_: retired, disabled, archived

**Firing**:
A **Watch**'s condition becoming met for one **Sailing**; it repeats only if the condition lapses and returns, or the price falls below the price at the last **Firing**.
_Avoid_: alert, trigger, hit

**Sailing**:
One specific cruise departure as one deal sells it: a ship, a start date and its itinerary of ports, stored once per FastDeal #. The same ship, date, start **Port** and length can be sold as several **Sailings** (an end **Port**, a package or a price apart); each has its own **Price Observations**, **Watch** state and **Firings**.
_Avoid_: cruise, trip, voyage

**Cruisetour**:
A **Sailing** sold with nights on land, a land tour or hotel stay, before or after the cruise; it may start or end at an inland **Port**.
_Avoid_: cruise tour, land package

**Deal**:
A per-person price vacationstogo lists for a **Sailing** in one cabin class.
_Avoid_: offer, fare, listing

**Price Observation**:
One **Deal** price as seen at one moment; graphs are drawn from these over time.
_Avoid_: snapshot, sample

**Journey**:
An ordered list of **Sailings**, possibly on different cruise lines, where each departs from the **Port** the previous one ended in, or one a **Transfer** away, after zero or more days ashore. Found from the stored catalog (each **Sailing** at its latest **Price Observation** of the last 2 days), never by fetching; only verifying fetches.
_Avoid_: itinerary (that is one **Sailing**'s ports), route, chain, trip

**Port**:
Where a ship docks, as the site's row port id names it, after **Port Aliases** are merged; the place a **Journey** chains on. The site's "City (Port)" labels, such as "Paris (Le Havre)", name the city a Port serves, not the Port. A Port has a country (its `country` in `ports.toml`); a **Journey**'s start or end may be a country, meaning every Port with it.
_Avoid_: Port City, city, destination

**Port Alias**:
Two or more site port ids for the same dock area, merged into one **Port**; for example "Bali" and "Benoa, Bali".
_Avoid_: Port City, port group

**Transfer**:
A **Journey** hop between two different **Ports**, by any means, where one **Sailing** ends and the next begins, or from where a **Journey** starts or to where it ends; for example, Le Havre to Southampton, or Seward to Whittier. Only its straight-line distance counts.
_Avoid_: connection, layover, transit

**Cabin**:
What a **Journey** search prices **Sailings** at: `cheapest` (the site's cheapest class at each **Sailing**, which may be above inside; each **Sailing** in a **Journey** says which class its price is for), `inside` (a real inside cabin only), `oceanview`, `balcony` or `suite` (that class's own **Deal** series, fed by `catalog refresh --cabin`; a **Sailing** with no available price in it is left out). Chosen per search (`--cabin`, saved as `cabin`); freshness and verify follow it.
_Avoid_: class (alone), room type, category

**Ranking objective**:
What makes one **Journey** better than another, chosen per search (`--rank`, saved as `rank`): cost per night (the default), cheapest, fastest (fewest total days), earliest (earliest arrival) or longest. The #1 **Journey** is exact for every objective; lower ranks are approximate.
_Avoid_: sort, score, order

**Must-visit**:
A list of **Ports** (or countries) a **Journey** has to touch, each entry satisfied by any one of its **Ports**. A **Port** is touched when a **Sailing** starts or ends there; ports of call don't count.
_Avoid_: waypoint, via, stopover
