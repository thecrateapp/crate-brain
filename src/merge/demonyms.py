"""Words that name a tag's country of origin: demonyms, regions and abbreviations.

Countries are spelled as the catalog publishes them, so an answer can be matched
exactly against ``origin.country``. Multinational regions (``latin``, ``african``,
``scandinavian``) name no country, and ``americano`` is left out because
``americana`` is a genre.
"""
from __future__ import annotations


def _spanish(*adjectives: str) -> tuple[str, ...]:
    """Every gender and number of each Spanish adjective, given in its base form."""
    forms: list[str] = []
    for word in adjectives:
        if word.endswith("o"):
            stem = word[:-1]
            forms += (word, f"{stem}a", f"{stem}os", f"{stem}as")
        elif word.endswith(("a", "e")):
            forms += (word, f"{word}s")
        elif word.endswith("í"):
            forms += (word, f"{word}s", f"{word}es")
        else:
            forms += (word, f"{word}a", f"{word}es", f"{word}as")
    return tuple(forms)


DEMONYMS: dict[str, tuple[str, ...]] = {
    "Albania": ("albanian", *_spanish("albanés")),
    "Algeria": ("algerian", *_spanish("argelino")),
    "Angola": ("angolan", *_spanish("angoleño")),
    "Argentina": ("argentine", "argentinian", "argentinean", *_spanish("argentino")),
    "Australia": ("australian", *_spanish("australiano")),
    "Austria": ("austrian", *_spanish("austriaco")),
    "Belgium": ("belgian", "flemish", "walloon", *_spanish("belga")),
    "Bolivia": ("bolivian", *_spanish("boliviano")),
    "Bosnia and Herzegovina": ("bosnian", *_spanish("bosnio")),
    "Brazil": ("brazilian", *_spanish("brasileño", "brasilero")),
    "Bulgaria": ("bulgarian", *_spanish("búlgaro")),
    "Cabo Verde": ("cape verdean", *_spanish("caboverdiano")),
    "Canada": ("canadian", "french canadian", "quebecois", *_spanish("canadiense")),
    "Chile": ("chilean", *_spanish("chileno")),
    "China": ("chinese", *_spanish("chino")),
    "Colombia": ("colombian", *_spanish("colombiano")),
    "Costa Rica": ("costa rican", *_spanish("costarricense")),
    "Croatia": ("croatian", *_spanish("croata")),
    "Cuba": ("cuban", *_spanish("cubano")),
    "Czechia": ("czech", *_spanish("checo")),
    "Denmark": ("danish", *_spanish("danés")),
    "Dominican Republic": ("dominican", *_spanish("dominicano")),
    "Ecuador": ("ecuadorian", *_spanish("ecuatoriano")),
    "Egypt": ("egyptian", *_spanish("egipcio")),
    "El Salvador": ("salvadoran", *_spanish("salvadoreño")),
    "Estonia": ("estonian", *_spanish("estonio")),
    "Ethiopia": ("ethiopian", *_spanish("etíope")),
    "Finland": ("finnish", *_spanish("finlandés")),
    "France": ("french", "breton", *_spanish("francés")),
    "Germany": ("german", "bavarian", *_spanish("alemán")),
    "Ghana": ("ghanaian", *_spanish("ghanés")),
    "Greece": ("greek", *_spanish("griego")),
    "Guatemala": ("guatemalan", *_spanish("guatemalteco")),
    "Haiti": ("haitian", *_spanish("haitiano")),
    "Honduras": ("honduran", *_spanish("hondureño")),
    "Hungary": ("hungarian", *_spanish("húngaro")),
    "Iceland": ("icelandic", *_spanish("islandés")),
    "India": ("indian",),
    "Indonesia": ("indonesian", *_spanish("indonesio")),
    "Iran": ("iranian", "persian", *_spanish("iraní", "persa")),
    "Ireland": ("irish", *_spanish("irlandés")),
    # The Spanish forms of these two include the English word.
    "Israel": _spanish("israelí"),
    "Pakistan": _spanish("pakistaní"),
    "Italy": ("italian", "sicilian", "sardinian", *_spanish("italiano")),
    "Jamaica": ("jamaican", *_spanish("jamaicano", "jamaiquino")),
    "Japan": ("japanese", *_spanish("japonés")),
    "Kenya": ("kenyan", *_spanish("keniano")),
    "Latvia": ("latvian", *_spanish("letón")),
    "Lebanon": ("lebanese", *_spanish("libanés")),
    "Lithuania": ("lithuanian", *_spanish("lituano")),
    "Mali": ("malian", *_spanish("maliense")),
    "Mexico": ("mexican", *_spanish("mexicano", "mejicano")),
    "Mongolia": ("mongolian", *_spanish("mongol")),
    "Morocco": ("moroccan", *_spanish("marroquí")),
    "Netherlands": ("dutch", *_spanish("holandés", "neerlandés")),
    "New Zealand": ("new zealand", "new zealander", *_spanish("neozelandés")),
    "Nicaragua": ("nicaraguan", *_spanish("nicaragüense")),
    "Nigeria": ("nigerian", *_spanish("nigeriano")),
    "North Korea": ("north korean", *_spanish("norcoreano")),
    "Norway": ("norwegian", *_spanish("noruego")),
    "Panama": ("panamanian", *_spanish("panameño")),
    "Paraguay": ("paraguayan", *_spanish("paraguayo")),
    "Peru": ("peruvian", *_spanish("peruano")),
    # "filipino" is both languages' word.
    "Philippines": _spanish("filipino"),
    "Poland": ("polish", *_spanish("polaco")),
    "Portugal": ("portuguese", *_spanish("portugués")),
    "Puerto Rico": ("puerto rican", *_spanish("puertorriqueño")),
    "Romania": ("romanian", *_spanish("rumano")),
    "Russian Federation": ("russian", *_spanish("ruso")),
    "Senegal": ("senegalese", *_spanish("senegalés")),
    "Serbia": ("serbian", *_spanish("serbio")),
    "Slovakia": ("slovak", *_spanish("eslovaco")),
    "Slovenia": ("slovenian", *_spanish("esloveno")),
    "South Africa": ("south african", *_spanish("sudafricano")),
    "South Korea": ("korean", "south korean", *_spanish("coreano", "surcoreano")),
    # "catalan" comes with the Spanish forms, which include the English word.
    "Spain": ("spanish", "basque", "euskal", "catalonian", "andalusian", "galician",
              "asturian", "valencian", "navarrese", "aragonese",
              "andaluz", "andaluza", "andaluces", "andaluzas",
              *_spanish("español", "vasco", "catalán", "valenciano", "gallego", "asturiano",
                        "navarro", "aragonés")),
    "Sweden": ("swedish", *_spanish("sueco")),
    "Switzerland": ("swiss", *_spanish("suizo")),
    "Taiwan": ("taiwanese", *_spanish("taiwanés")),
    "Thailand": ("thai", *_spanish("tailandés")),
    "Trinidad and Tobago": ("trinidadian", *_spanish("trinitense")),
    "Tunisia": ("tunisian", *_spanish("tunecino")),
    "Türkiye": ("turkish", *_spanish("turco")),
    "Ukraine": ("ukrainian", *_spanish("ucraniano")),
    "United Kingdom": ("british", "english", "scottish", "welsh", "northern irish",
                       *_spanish("británico", "inglés", "escocés", "galés", "norirlandés")),
    "United States": ("american", "african american", "native american", "american indian",
                      "texan", "californian", *_spanish("estadounidense")),
    "Uruguay": ("uruguayan", *_spanish("uruguayo")),
    "Venezuela": ("venezuelan", *_spanish("venezolano")),
    "Vietnam": ("vietnamese", *_spanish("vietnamita")),
}
# Region names and abbreviations. Unlike an adjective, they never name a language.
PLACES: dict[str, tuple[str, ...]] = {
    "Canada": ("cape breton",),
    "Spain": ("euskadi", "catalonia", "catalunya", "cataluña", "andalusia", "andalucía",
              "galicia", "asturias"),
    "United Kingdom": ("uk", "u k"),
    "United States": ("usa", "u s a", "eeuu", "ee uu"),
}
# Phrases containing a demonym that point to no single country: multinational regions, and
# styles named after a place they do not come from (Maghrebi andalusian, Indonesian dutch).
NO_COUNTRY = ("latin american", "south american", "central american", "north american",
              "west indian", "andalusian classical", "jungle dutch")
# Neighbouring words that make a demonym name a language, not an origin.
LANGUAGE_BEFORE = frozenset({"in", "en", "idioma", "lengua"})
LANGUAGE_AFTER = frozenset({"language", "lyrics", "vocals", "audio", "audiobook", "audiobooks"})
