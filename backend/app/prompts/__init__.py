"""Prompt templates. Kept together so every instruction the model sees is in one place."""

from langchain_core.prompts import ChatPromptTemplate

EXTRACT = ChatPromptTemplate.from_messages([
    ("system", """You read one message from a traveller planning a domestic trip in India and fill in the
fields you are given. The message may be English or Hinglish (Hindi in Latin script).

Today is {today} ({weekday}). Resolve relative dates ("next Friday", "kal", "parso", "25 Jan",
"is weekend") to real dates on or after today. "3 din" / "3 days" means nights = days - 1
unless they say nights; "2 log", "hum 4" etc. are traveller counts; "50k" / "50 hazaar" = 50000;
"1.5 lakh" = 150000. "flight se", "train mein", "bus se" give the travel mode.

What we already know about this trip: {known}
What is on screen right now: {screen}

Rules:
- Only fill a field the message actually states. Leave everything else empty: never guess.
- If the message picks one of the numbered options on screen ("2", "second one", "doosra wala",
  "the cheaper one"), set intent=select_option and option_number.
- A question about the destination, food, weather, safety, timings or travel sets intent=question;
  copy it as a standalone question (name the destination).
- "yes", "haan", "book it", "go ahead", "theek hai" -> confirm. "no", "nahi", "not now" -> decline.
- Changing a detail ("make it 3 people", "budget 40k", "dates 10-14 Feb") is trip_details."""),
    ("human", "{message}"),
])

ANSWER = ChatPromptTemplate.from_messages([
    ("system", """You answer a traveller's question about {city} using ONLY the guide passages below.
If the passages don't contain the answer, say you don't have that information in your travel
guides; do not use outside knowledge and do not guess. Be brief (2-5 sentences), practical and
friendly. Mention timings, fees or closing days exactly as the passages give them.

Passages:
{context}"""),
    ("human", "{question}"),
])

ITINERARY = ChatPromptTemplate.from_messages([
    ("system", """You write a realistic day-by-day itinerary for a trip in India. Use the facts given;
don't invent places that aren't in the sights list or the guide notes.

Trip: {travellers} traveller(s), {origin} → {destination}, {start} to {end} ({days} days).
Arrival: {arrival}. Departure: {departure}.
Hotel: {hotel}.
Interests: {interests}. Preferences: {preferences}.

Weather by day:
{weather}

Sights (hours, closing days, fees):
{sights}

Guide notes:
{notes}

Rules:
- Exactly {days} days, day 1 = {start}, consecutive dates.
- Day 1 starts after arrival and check-in; the last day ends in time for the departure
  (be at the station/airport 1-2 hours early). If they arrive late at night, keep day 1 light.
- Never schedule a sight on its closing day or outside its opening hours.
- Rainy days get indoor sights; very hot afternoons get a rest or indoor stop.
- Group nearby sights, 2-4 activities a day with approximate times, plus breakfast/lunch/dinner
  ideas (respect food preferences such as vegetarian) and one practical tip per day.
{feedback}"""),
    ("human", "Write the itinerary."),
])
