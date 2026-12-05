# Borrador de la lista de sellos destacados

Estado: **validado el 2026-12-05 como muestra inicial**. Las 77 entradas están en
`src/merge/featured_labels.toml` con `reviewed = true`; las cifras de esta tabla son las
anteriores a esa validación. Acompaña al
[diseño de facetas y sellos](2026-12-05-facets-and-labels-design.md).

Son 77 candidatos que propongo de memoria, no por ningún criterio medido. El identificador es el
del sello con más ediciones entre los de nombre equivalente en el volcado de MusicBrainz del
snapshot `auto/2026-12-04`. Esa selección automática **falló en dos casos** (Two-Tone y BCore,
corregidos a mano), así que cada identificador hay que comprobarlo.

- **Ediciones:** ediciones de MusicBrainz con ese identificador, en todo el catálogo.
- **Biblioteca:** discos de tu biblioteca con el sello en una edición oficial del primer año /
  solo en ediciones posteriores. Solo MusicBrainz y solo ese identificador.
- **IDs homónimos:** otros sellos con ediciones y nombre equivalente; no se unen solos.
- **En un tag:** propuesta de cómo reconocerlo. «Con `records` o tag entero» para palabras
  corrientes o con choques medidos (`k-pop`, `sun is shining`, `sarah mclachlan`).

| Sello | Faceta | ID de MusicBrainz | Ediciones | Biblioteca: original / reedición | IDs homónimos | En un tag |
|---|---|---|---:|---:|---:|---|
| Sub Pop Records | `sub pop` | `38dc88de-7720-4100-9d5b-3cdc41b0c474` | 3278 | 23 / 5 | 0 | en cualquier parte |
| Dischord Records | `dischord` | `2954d038-b2af-495a-b3b7-ab8028c672c4` | 501 | 29 / 0 | 0 | en cualquier parte |
| Relapse Records | `relapse` | `4189cc4f-fb38-4d62-8271-dbd247585117` | 2285 | 140 / 37 | 1 | en cualquier parte |
| Warp | `warp` | `46f0f4cd-8aab-4b33-b698-f459faf64190` | 2560 | 75 / 4 | 3 | en cualquier parte |
| SST Records | `sst` | `361acf91-04bb-4e85-8485-28a4d00d1e56` | 588 | 31 / 5 | 1 | en cualquier parte |
| Touch and Go Records | `touch and go` | `9a2cad26-48de-4e7c-97a5-354f52c6e027` | 567 | 17 / 2 | 1 | en cualquier parte |
| 4AD | `4ad` | `a539bb1e-f2e1-4b45-9db8-8053841e7503` | 2901 | 41 / 2 | 1 | en cualquier parte |
| Factory | `factory` | `a2faf590-58fc-4e9f-a85b-eaf6dc266317` | 467 | 9 / 0 | 6 | con `records` o tag entero |
| Rough Trade | `rough trade` | `2276f06e-f65a-4d61-9dee-9f95ff4b775c` | 1692 | 28 / 5 | 5 | en cualquier parte |
| Creation Records | `creation` | `73fc1220-d52c-478c-883c-124c1bf38b95` | 907 | 14 / 1 | 2 | con `records` o tag entero |
| Mute | `mute` | `e0b106a5-4add-4839-9e40-c192457e1bf8` | 4810 | 131 / 52 | 2 | con `records` o tag entero |
| Motown | `motown` | `8e479e57-ef44-490c-b75d-cd28df89bf1b` | 4316 | 3 / 0 | 3 | en cualquier parte |
| Stax | `stax` | `3d60c9cf-c020-49e8-a803-2189c146b880` | 904 | 0 / 0 | 1 | en cualquier parte |
| Blue Note | `blue note` | `713c4a95-6616-442b-9cf6-14e1ddfd5946` | 7087 | 2 / 0 | 1 | en cualquier parte |
| impulse! | `impulse` | `93c3b044-2b4e-4239-a73b-8fb76f3e6ca9` | 1643 | 0 / 0 | 7 | con `records` o tag entero |
| ECM Records | `ecm` | `1edf842b-d727-4d27-8db6-f31882443f89` | 3036 | 0 / 0 | 1 | en cualquier parte |
| Chess | `chess` | `6c6eb4e5-f7c7-48bd-93d2-4901b4971e12` | 700 | 0 / 1 | 1 | con `records` o tag entero |
| Sun | `sun` | `ad22f881-fe99-45a6-b744-28a72e308a05` | 235 | 0 / 0 | 13 | con `records` o tag entero |
| Def Jam Recordings | `def jam` | `a92d1684-4edb-48aa-b913-30e9da213004` | 3450 | 13 / 0 | 4 | en cualquier parte |
| Tommy Boy | `tommy boy` | `dd13c200-c9c9-4671-85f8-2dbff1319e3f` | 851 | 14 / 1 | 1 | en cualquier parte |
| Stones Throw Records | `stones throw` | `f1b83107-23e5-41a3-ab1b-2a36965cf77b` | 1068 | 6 / 0 | 0 | en cualquier parte |
| Ninja Tune | `ninja tune` | `dc940013-b8a8-4362-a465-291026c04b42` | 2326 | 34 / 3 | 0 | en cualquier parte |
| Rhymesayers Entertainment | `rhymesayers` | `d8d53751-d146-41dc-a95b-58332e41e03f` | 658 | 1 / 4 | 0 | en cualquier parte |
| Death Row Records | `death row` | `2285cdbd-a7b6-464a-9bc0-c549051454d9` | 344 | 0 / 0 | 1 | en cualquier parte |
| Epitaph | `epitaph` | `1bfd06be-a6ed-4ced-8159-7d4d2923a40c` | 2559 | 126 / 16 | 1 | con `records` o tag entero |
| Fat Wreck Chords | `fat wreck chords` | `f8dfdee7-b4db-4ee9-9439-f4559f967169` | 1339 | 5 / 0 | 0 | en cualquier parte |
| Alternative Tentacles | `alternative tentacles` | `f1273178-651b-4d02-8f21-4ab1ec5a689a` | 555 | 5 / 3 | 2 | en cualquier parte |
| Crass Records | `crass` | `3ec71e7a-2167-4b49-b66d-ab741f655144` | 101 | 1 / 0 | 0 | con `records` o tag entero |
| Earache Records | `earache` | `1b1e78a5-f05c-465e-b1f6-16a3b8077500` | 1724 | 56 / 4 | 0 | con `records` o tag entero |
| Roadrunner Records | `roadrunner` | `5899271b-a77a-4081-93a9-0bd05b9b4180` | 4967 | 131 / 18 | 2 | en cualquier parte |
| Metal Blade Records | `metal blade` | `88aa805c-6cbe-45d2-b43e-156e94090da9` | 3924 | 98 / 12 | 0 | en cualquier parte |
| Nuclear Blast | `nuclear blast` | `3bc70925-d654-4906-b7c0-5135d993495e` | 6256 | 121 / 7 | 2 | en cualquier parte |
| Peaceville | `peaceville` | `8d4c9b9a-05cb-4eec-a354-62638559b717` | 1233 | 33 / 15 | 1 | en cualquier parte |
| Southern Lord | `southern lord` | `3b78c7e5-6292-4f6b-b921-bdcbe681ea27` | 650 | 47 / 14 | 1 | en cualquier parte |
| Hydra Head Records | `hydra head` | `4d204722-f022-4b6e-8b76-0e06a45ffcdc` | 330 | 27 / 4 | 0 | en cualquier parte |
| Neurot Recordings | `neurot` | `90f4b73e-9367-4020-86c3-34ea4bb83014` | 274 | 14 / 6 | 0 | en cualquier parte |
| Ipecac Recordings | `ipecac` | `1ead555f-78d5-4d8a-aab5-d69f4013a0ac` | 666 | 49 / 11 | 1 | en cualquier parte |
| Matador | `matador` | `229bd4be-8cd7-442c-85b0-5007ea353abc` | 2336 | 21 / 10 | 2 | con `records` o tag entero |
| Merge Records | `merge` | `5a4f8d65-681e-4a1f-85a8-a874c9513888` | 1859 | 8 / 3 | 1 | con `records` o tag entero |
| Domino | `domino` | `bfe26801-a86f-49b9-8502-05ae80b02594` | 3285 | 18 / 2 | 12 | con `records` o tag entero |
| Kill Rock Stars | `kill rock stars` | `a16c4ee6-8f6b-4314-9701-465c2e11dffe` | 834 | 0 / 0 | 0 | en cualquier parte |
| K | `k` | `bb1f7af7-67d5-417a-8dbe-2025caffe9a0` | 568 | 0 / 0 | 8 | con `records` o tag entero |
| Sarah Records | `sarah` | `310ed7bf-30ca-4fd2-8466-2e9f892d7273` | 165 | 0 / 0 | 0 | con `records` o tag entero |
| Postcard Records | `postcard` | `6e65d9ab-b2ad-4f24-8723-f39a169c7bcd` | 33 | 0 / 0 | 1 | con `records` o tag entero |
| Two-Tone Records | `2 tone records` | `4290c2b1-667b-41ae-b36f-2f2ba43bce0a` | 82 | 0 / 0 | 3 | con `records` o tag entero |
| Stiff Records | `stiff` | `df57ad64-fae7-4976-a8a0-d6d344867e09` | 416 | 0 / 0 | 0 | con `records` o tag entero |
| Trojan Records | `trojan` | `5bda15e5-d721-4f01-bdc1-24ed2f712712` | 1001 | 0 / 0 | 2 | con `records` o tag entero |
| Studio One | `studio one` | `f276f83e-e35b-4767-ba67-904ecff2cab6` | 288 | 0 / 0 | 4 | con `records` o tag entero |
| Greensleeves Records | `greensleeves` | `52990ee0-c1ab-4d8b-b0cb-d930c17c7fe2` | 626 | 0 / 0 | 1 | en cualquier parte |
| Fania | `fania` | `a00f1d54-2e47-492b-b24b-3b994b2ba0c4` | 698 | 0 / 0 | 1 | en cualquier parte |
| R&S Records | `r&s` | `77bc13d5-ad62-4a2a-afd8-7e184f090708` | 754 | 1 / 2 | 1 | en cualquier parte |
| Underground Resistance | `underground resistance` | `cdcb1267-0cb1-4c36-ac8c-41049bd048c2` | 159 | 1 / 0 | 0 | en cualquier parte |
| Transmat | `transmat` | `632654bd-b625-43e2-9be2-06996121656f` | 57 | 0 / 0 | 0 | en cualquier parte |
| Metroplex | `metroplex` | `490dbfcc-04b5-4660-9a64-a4cd66c1fd4b` | 59 | 0 / 0 | 0 | en cualquier parte |
| Trax Records | `trax` | `5b945833-f22e-4a3f-b59c-83ca1baae35b` | 184 | 0 / 0 | 4 | con `records` o tag entero |
| Hyperdub | `hyperdub` | `d73fd0e0-8799-4506-ad1b-6342bf46fc77` | 483 | 5 / 0 | 0 | en cualquier parte |
| Planet Mu | `planet mu` | `b4edce40-090f-4956-b82a-5d9d285da40b` | 791 | 19 / 0 | 0 | en cualquier parte |
| Rephlex | `rephlex` | `820fa04e-9927-40bb-a6c5-1bf883b159c7` | 342 | 8 / 0 | 0 | en cualquier parte |
| Kompakt | `kompakt` | `bc0bb9db-43fc-4f1d-96f5-a40ae17b4d5d` | 764 | 8 / 0 | 0 | en cualquier parte |
| Wax Trax! Records | `wax trax` | `6dcd6d65-e0f2-47a3-84ac-00c2d29267af` | 404 | 9 / 3 | 0 | en cualquier parte |
| Amphetamine Reptile Records | `amphetamine reptile` | `0e17e742-057c-4ee8-af67-cf9090089877` | 380 | 8 / 1 | 0 | en cualquier parte |
| Drag City | `drag city` | `b5d3c9c7-5f73-4ebc-b400-e5075c9101a4` | 1322 | 4 / 1 | 0 | en cualquier parte |
| Thrill Jockey | `thrill jockey` | `5194917c-215b-4094-b5ec-4005e408b2df` | 1083 | 29 / 10 | 1 | en cualquier parte |
| Constellation | `constellation` | `3496ee09-46bf-4bfd-92f1-38593e24d987` | 357 | 3 / 0 | 5 | con `records` o tag entero |
| kranky | `kranky` | `4536e738-6350-4cae-af70-79d56d106c45` | 430 | 0 / 0 | 0 | en cualquier parte |
| Saddle Creek Records | `saddle creek` | `006ea2fb-e616-4743-924a-8bda90fff909` | 568 | 8 / 0 | 0 | en cualquier parte |
| Deathwish | `deathwish` | `2d106e3c-96ef-433e-935f-00b6b505ae0f` | 409 | 42 / 7 | 0 | con `records` o tag entero |
| Revelation Records | `revelation` | `48ed026d-bf1a-4c6e-8860-d21cd440b60e` | 289 | 8 / 2 | 8 | con `records` o tag entero |
| Victory Records | `victory` | `f4d6991e-3385-46aa-b643-9223ee94354f` | 840 | 48 / 4 | 16 | con `records` o tag entero |
| Oihuka | `oihuka` | `3b076d05-ddc6-4ee2-a0e4-4dd4da95220c` | 220 | 23 / 10 | 0 | en cualquier parte |
| Soñua | `soñua` | `5804f43b-51bc-4321-a323-16c49d6230cf` | 17 | 7 / 0 | 0 | en cualquier parte |
| Esan Ozenki Records | `esan ozenki` | `3504e3d5-9be3-42b4-893b-0c452d472069` | 142 | 33 / 4 | 0 | en cualquier parte |
| Discos Suicidas | `discos suicidas` | `de1466be-c2ef-4d9b-8448-4879e1b9f267` | 127 | 7 / 4 | 0 | en cualquier parte |
| Elefant Records | `elefant` | `59dbf7f7-da6e-4795-8465-eb612639a39b` | 651 | 2 / 0 | 1 | con `records` o tag entero |
| Subterfuge Records | `subterfuge` | `337bf4b6-4a04-49cc-b7b5-614e4b5d83a5` | 415 | 5 / 0 | 0 | con `records` o tag entero |
| Munster Records | `munster` | `73c653be-34e2-4abb-89f2-cb6475e12b67` | 274 | 1 / 3 | 0 | en cualquier parte |
| BCore Disc | `bcore` | `a4d9f092-b754-4f02-978c-f9ed2bab1714` | 259 | 4 / 1 | 1 | en cualquier parte |

## Cómo revisar

Marca lo que quitarías, lo que falta y los identificadores dudosos. Los sellos hijos o
reediciones con nombre propio solo entran si se añaden sus identificadores. Los ceros en
«Biblioteca» no descartan un sello: sirven para listas y radios cuando añadas sus discos.
