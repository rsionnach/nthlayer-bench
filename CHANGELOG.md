# Changelog — nthlayer-bench (Tier 3)

This file narrates the build sequence behind the initial state of this repository,
in prose. The repository was created from working code that had been developed
across the ecosystem under the v1.5 epic plan; we did not reconstruct phase-by-phase
git history because that history did not exist as commits at the time the work
was being done. This narrative is the honest substitute.

## [1.19.2](https://github.com/rsionnach/nthlayer-bench/compare/v1.19.1...v1.19.2) (2027-01-01)


### Bug Fixes

* a quit waits for the decisions being sent (opensrm-5b6eg) ([f67eba8](https://github.com/rsionnach/nthlayer-bench/commit/f67eba8e9ef4d31f93401472bbe736b3adef760a))

## [1.19.1](https://github.com/rsionnach/nthlayer-bench/compare/v1.19.0...v1.19.1) (2026-12-31)


### Bug Fixes

* Enter acts once, in its turn, in a decision dialog (opensrm-px6si) ([b67c34f](https://github.com/rsionnach/nthlayer-bench/commit/b67c34fb3ecb90152f3c2965f2380b8ea653d6de))

## [1.19.0](https://github.com/rsionnach/nthlayer-bench/compare/v1.18.0...v1.19.0) (2026-12-31)


### Features

* say more when a decision is held up, opensrm-cmncy ([f46b55a](https://github.com/rsionnach/nthlayer-bench/commit/f46b55ab6a3a4da405e28bc6548edffaac7d0663))


### Bug Fixes

* a key that comes with Enter is not sent, opensrm-fwpka ([8724f58](https://github.com/rsionnach/nthlayer-bench/commit/8724f58689dc6d179ee9fdbc9adeecfa5f921fc5))
* keep the order of keys that come at once, opensrm-fwpka ([43b491d](https://github.com/rsionnach/nthlayer-bench/commit/43b491db1106c8641f4a574d9a45d61e5f214ce9))
* log what held a decision up, opensrm-cmncy ([04f6b4a](https://github.com/rsionnach/nthlayer-bench/commit/04f6b4a52a90d6ae07cc2d8bf558cb5eef08ed2e))

## [1.18.0](https://github.com/rsionnach/nthlayer-bench/compare/v1.17.0...v1.18.0) (2026-12-30)


### Features

* keep a refused note when its case is closed, opensrm-2fq3t ([83f537b](https://github.com/rsionnach/nthlayer-bench/commit/83f537ba82fa4b88d67deac53db5ddc72830aa2b))


### Bug Fixes

* a broken folder fills no input by itself, opensrm-2fq3t ([82f257b](https://github.com/rsionnach/nthlayer-bench/commit/82f257be08b027fe4ccc0351b3bc80a6e2206371))
* a failing disk hides no draft, opensrm-2fq3t ([2b54a92](https://github.com/rsionnach/nthlayer-bench/commit/2b54a926616566c5986b74a9974686e2d5f16abd))
* find a draft written before core named you, opensrm-2fq3t ([5b06525](https://github.com/rsionnach/nthlayer-bench/commit/5b065257cb5be76a740ef267b4f40597c74941ed))
* the first key no longer replaces a kept note, opensrm-2fq3t ([03d1d69](https://github.com/rsionnach/nthlayer-bench/commit/03d1d690f5a11e55ce50e3a943edfab3810302de))

## [1.17.0](https://github.com/rsionnach/nthlayer-bench/compare/v1.16.2...v1.17.0) (2026-12-30)


### Features

* keep unsent notes across a restart, opensrm-09d3 ([fc596cc](https://github.com/rsionnach/nthlayer-bench/commit/fc596ccd77ea60f67f971c5c9cf990900dfa7525))


### Bug Fixes

* a core that is down no longer holds up the start, opensrm-09d3 ([51c569a](https://github.com/rsionnach/nthlayer-bench/commit/51c569a29d242de2ec0db02ce38955209d7d5d63))
* three rare failures of the note store, opensrm-09d3 ([bfcb549](https://github.com/rsionnach/nthlayer-bench/commit/bfcb549fb5f0f1f5120c7389af16a2c2ee19c695))
* what a note's age and author mean, opensrm-09d3 ([d4080a1](https://github.com/rsionnach/nthlayer-bench/commit/d4080a1869a3d4bca2546b2ecfb322273fe6be5b))


### Documentation

* advisory fold-ins for the note store, opensrm-09d3 ([6ded4fd](https://github.com/rsionnach/nthlayer-bench/commit/6ded4fd4f0601e7c63fcbf5ba627dca5669e2cda))
* name where core's 409 comes from, opensrm-09d3 ([a6abd12](https://github.com/rsionnach/nthlayer-bench/commit/a6abd12937094147a8acf598fe62ca5dede0a032))

## [1.16.2](https://github.com/rsionnach/nthlayer-bench/compare/v1.16.1...v1.16.2) (2026-12-30)


### Bug Fixes

* a lock edited in a merge is someone's work too, opensrm-qr1w ([f96a8a1](https://github.com/rsionnach/nthlayer-bench/commit/f96a8a103bc36e7d010342a2e3047d3c08d29cab))
* judge the lock's branch by who committed, opensrm-qr1w ([cc9f3aa](https://github.com/rsionnach/nthlayer-bench/commit/cc9f3aa9320a7079c4d1124ffaf971e2567a6394))
* keep every fix pushed to the lock's pull request, opensrm-qr1w ([f627be0](https://github.com/rsionnach/nthlayer-bench/commit/f627be0141a57211c2f6eea1a3f1c5e14b3761e8))
* propose a reverted upgrade again, opensrm-qr1w ([a504e48](https://github.com/rsionnach/nthlayer-bench/commit/a504e484d71c5e343a9690aaac9c4e63af997b44))
* refresh the Python dependencies each week, opensrm-qr1w ([e81203c](https://github.com/rsionnach/nthlayer-bench/commit/e81203c12095183738082ecfe514d72a1749708e))
* the lock refresh leaves nothing behind unsaid, opensrm-qr1w ([bfd7964](https://github.com/rsionnach/nthlayer-bench/commit/bfd7964be5ef1a2848123a5c21a33254bdd68bdf))


### Documentation

* advisory fold-ins for the lock refresh, opensrm-qr1w ([a14c6c2](https://github.com/rsionnach/nthlayer-bench/commit/a14c6c264ea609c92349f4346a61d9fa28558fe3))

## [1.16.1](https://github.com/rsionnach/nthlayer-bench/compare/v1.16.0...v1.16.1) (2026-12-29)


### Bug Fixes

* a failed agent's status line stands out, opensrm-hyd4k ([e67e695](https://github.com/rsionnach/nthlayer-bench/commit/e67e69552c5f1d39291dd870a91bdf386025feca))
* a lease that outlasts any write, for any case id, opensrm-o6c5 ([e7f4b68](https://github.com/rsionnach/nthlayer-bench/commit/e7f4b68977027559c32ed7cb901a8e4567ca68a4))
* one decision on a case at a time, opensrm-o6c5 ([52a767d](https://github.com/rsionnach/nthlayer-bench/commit/52a767dd5944eb13082cead0b80f509ee0600778))
* release a lease whose answer was lost, opensrm-o6c5 ([962dfec](https://github.com/rsionnach/nthlayer-bench/commit/962dfec8e17654042b4e5a315fbb398d51bc56c3))


### Documentation

* advisory fold-ins for the decision lease, opensrm-96myy ([6062807](https://github.com/rsionnach/nthlayer-bench/commit/6062807794aa7edd7161121b31b64270b1da451b))

## [1.16.0](https://github.com/rsionnach/nthlayer-bench/compare/v1.15.0...v1.16.0) (2026-12-29)


### Features

* a covered panel does not poll core · opensrm-oicu ([d722bd1](https://github.com/rsionnach/nthlayer-bench/commit/d722bd1ff93f407af71a12fef63d747b8bf1dbca))


### Bug Fixes

* a panel covered again at once does not read · opensrm-oicu ([e5dd0e3](https://github.com/rsionnach/nthlayer-bench/commit/e5dd0e3466f7f3278e908e93fb974711769d9852))
* look for no snapshot a case does not name · opensrm-1krqj ([4a77e2d](https://github.com/rsionnach/nthlayer-bench/commit/4a77e2daa1c1ef109889419c319601d0dbd1fb18))
* read once more, await nothing after a failure · opensrm-hugtv ([00a3569](https://github.com/rsionnach/nthlayer-bench/commit/00a3569390dc776f4878667f5c9f58054617238e))
* the brief names the agent that failed · opensrm-m81ag ([7938c6a](https://github.com/rsionnach/nthlayer-bench/commit/7938c6a0e717ca18824d40fcd1bcdfa0a1e2ffc0))


### Documentation

* fold in the advisory notes · opensrm-hugtv ([9ef118a](https://github.com/rsionnach/nthlayer-bench/commit/9ef118a8e10e5b63325a117276dc31364dbb7f2b))

## [1.15.0](https://github.com/rsionnach/nthlayer-bench/compare/v1.14.0...v1.15.0) (2026-12-28)


### Features

* the operator is who core says · opensrm-hz6y ([aad9b0e](https://github.com/rsionnach/nthlayer-bench/commit/aad9b0e2d19886e8c6822c49ef8b0bf4ca3827f4))


### Documentation

* fold in the advisory notes · opensrm-hz6y ([4517471](https://github.com/rsionnach/nthlayer-bench/commit/4517471bcad7e10089911f51caceb5128ea83921))

## [1.14.0](https://github.com/rsionnach/nthlayer-bench/compare/v1.13.0...v1.14.0) (2026-12-28)


### Features

* show the manifest's context in the case detail [opensrm-tko8.6] ([9d24e39](https://github.com/rsionnach/nthlayer-bench/commit/9d24e392d10a194f79c91168a27ae840d703fbdf))


### Bug Fixes

* await an investigation communication did not wait for [opensrm-yur3] ([bbec3f5](https://github.com/rsionnach/nthlayer-bench/commit/bbec3f5ca30177e48a951ca10b0ff63abc6cc443))
* failed agents and slow context reads in the brief [opensrm-dolg] ([36ca7d7](https://github.com/rsionnach/nthlayer-bench/commit/36ca7d7d9babbe973523b216a1d49d32fe2e6baf))
* read a case as respond writes it, and only its own [opensrm-dolg] ([e312aba](https://github.com/rsionnach/nthlayer-bench/commit/e312aba83bbaadf48ebdc79a3f51e01ba11c9cac))
* say what became of an approved action in the brief [opensrm-yur3] ([79db723](https://github.com/rsionnach/nthlayer-bench/commit/79db7233e3f8e9b0f3c9307ed7fa05d6ca4ac397))
* tell the operator to take over when an agent failed [opensrm-yur3] ([5478678](https://github.com/rsionnach/nthlayer-bench/commit/5478678aa0963e0044df598561dfd150d13453af))


### Documentation

* name the hand-over once, and the readers' parts [opensrm-dolg] ([654c177](https://github.com/rsionnach/nthlayer-bench/commit/654c17705ed3957f73fdc21661ccfa3c2f4319ea))

## [1.13.0](https://github.com/rsionnach/nthlayer-bench/compare/v1.12.5...v1.13.0) (2026-12-28)


### Features

* track record fits an 80-column terminal (opensrm-c7ix) ([cc19156](https://github.com/rsionnach/nthlayer-bench/commit/cc19156c724951b24b7caa1731ea859e5f90317b))
* track record screen and simulated decisions (opensrm-c7ix) ([0dbccf4](https://github.com/rsionnach/nthlayer-bench/commit/0dbccf43be72da479eccd69a100adce533494c6c))


### Bug Fixes

* a slow core no longer freezes the panel it is read for (opensrm-is3o) ([18a9779](https://github.com/rsionnach/nthlayer-bench/commit/18a9779385b9d7056535d26ab697ebc76cce871b))
* only a panel's first read held up its keys (opensrm-is3o) ([91d2a1b](https://github.com/rsionnach/nthlayer-bench/commit/91d2a1bf9352acc1ae68a549e30b4955b1dfdcc3))
* open the rejected proposal's own case (opensrm-c7ix) ([e3507d7](https://github.com/rsionnach/nthlayer-bench/commit/e3507d73a3a28b27916cc14f2e306751f0e9f641))
* track record edge cases from review (opensrm-c7ix) ([16be2c3](https://github.com/rsionnach/nthlayer-bench/commit/16be2c374345623d7af93f8fef8836d192eea9fd))

## [1.12.5](https://github.com/rsionnach/nthlayer-bench/compare/v1.12.4...v1.12.5) (2026-12-27)


### Bug Fixes

* opensrm-055e stop a drain when core cannot take any note ([14925cf](https://github.com/rsionnach/nthlayer-bench/commit/14925cf451319901c5786aa00859d1ae1d94728e))
* opensrm-o5j3 follow the newest note from the end of the list ([1a2d0c8](https://github.com/rsionnach/nthlayer-bench/commit/1a2d0c80215dc693166e213220693a9d3d7cdfab))
* opensrm-o5j3 hold a refused note until it is saved ([4f74539](https://github.com/rsionnach/nthlayer-bench/commit/4f7453961162eed2cd7145bc4a94cf1f25a0307a))
* opensrm-o5j3 keep following when Down is pressed at the end ([e88dda6](https://github.com/rsionnach/nthlayer-bench/commit/e88dda6d4e047f34d41b4a93cd27ff1255e5cdbf))
* opensrm-o5j3 keep the note list and unsaved notes in place ([19b041a](https://github.com/rsionnach/nthlayer-bench/commit/19b041ad8f58c7848c17890d8012690c76ef4114))
* opensrm-o5j3 put the cursor after a note that is put back ([96198d9](https://github.com/rsionnach/nthlayer-bench/commit/96198d988ecefb9ff518b8098173d96ad83bd96e))
* opensrm-o5j3 say what is missing when a note's case is gone ([4dde105](https://github.com/rsionnach/nthlayer-bench/commit/4dde105754cac28be809da340208ced25540ca03))
* opensrm-o5j3.1 require textual 6, and test the declared floors ([eff57fc](https://github.com/rsionnach/nthlayer-bench/commit/eff57fcce5835f550f3f7e47cedb5f2f2a3a4f34))

## [1.12.4](https://github.com/rsionnach/nthlayer-bench/compare/v1.12.3...v1.12.4) (2026-12-27)


### Bug Fixes

* opensrm-wawm show operator notes, keep text typed meanwhile ([278d710](https://github.com/rsionnach/nthlayer-bench/commit/278d71088d37f8499abea3e574a6f02d63cc0d0f))
* opensrm-wawm.1 name operator notes in the post-incident review ([fe341d0](https://github.com/rsionnach/nthlayer-bench/commit/fe341d00753e8258c1e2753edb1de80879ccdf5e))
* opensrm-wawm.1 name review entries by their own type ([a096999](https://github.com/rsionnach/nthlayer-bench/commit/a096999e85562f66205889d3b387b25bda14d584))
* opensrm-wawm.1 one test of what a note is, for list and review ([e22f555](https://github.com/rsionnach/nthlayer-bench/commit/e22f5554ea9f52c36a24cf297b915d6f995d1e76))


### Documentation

* opensrm-wawm say which rows count as notes, and why ([3d3a590](https://github.com/rsionnach/nthlayer-bench/commit/3d3a590416ea6ca79db96cd819e68b6344348f70))

## [1.12.3](https://github.com/rsionnach/nthlayer-bench/compare/v1.12.2...v1.12.3) (2026-12-27)


### Bug Fixes

* opensrm-1jqk log a lasting failure once, say alerts are back ([608222a](https://github.com/rsionnach/nthlayer-bench/commit/608222a6bd8d0a0ad8bee9d6923b33e11a5c4c0f))
* opensrm-1jqk stay up on unexpected errors, escape core text ([9fe69c7](https://github.com/rsionnach/nthlayer-bench/commit/9fe69c752115b45904f2b45192e9b4459b3bc95a))
* opensrm-1jqk survive day-long outages, never send a note twice ([9b27a4e](https://github.com/rsionnach/nthlayer-bench/commit/9b27a4e19971929cd0be242662bdbb464acd3f95))
* opensrm-6ec6 drop a submit error whose note is already gone ([a82764c](https://github.com/rsionnach/nthlayer-bench/commit/a82764c2a46819ee743e5c0aefad00391dbb3d0d))
* opensrm-6ec6 keep the unsent-note warning, alert once per outage ([74be879](https://github.com/rsionnach/nthlayer-bench/commit/74be879b0293ad9e1c2768a1d67e2cb28b3c4c76))
* opensrm-6ec6 put the status first in a queued note's reason ([4a62b16](https://github.com/rsionnach/nthlayer-bench/commit/4a62b16d7caa0d49947f4113ce57b745d716b938))
* opensrm-6ec6 say why a queued note is still waiting ([7e100df](https://github.com/rsionnach/nthlayer-bench/commit/7e100dfb72aa7020746ff78c44f641d763a430c3))
* opensrm-6ec6 treat a 5xx answer to a note as not confirmed ([fd5920c](https://github.com/rsionnach/nthlayer-bench/commit/fd5920c929f9bc629239372d77152114e5852a53))

## [1.12.2](https://github.com/rsionnach/nthlayer-bench/compare/v1.12.1...v1.12.2) (2026-12-27)


### Bug Fixes

* case queue takes any case id, keeps the cursor · opensrm-9t7p ([0c2b707](https://github.com/rsionnach/nthlayer-bench/commit/0c2b70768edb7a0d4c73ede3bd8abea77cac008f))
* show the connection state on every screen · opensrm-8545 ([8b3fee0](https://github.com/rsionnach/nthlayer-bench/commit/8b3fee01b63cd0ff9f29b1c0b16bb7f6a294c1ed))

## [1.12.1](https://github.com/rsionnach/nthlayer-bench/compare/v1.12.0...v1.12.1) (2026-12-20)


### Documentation

* fold advisory notes into the guard comment · opensrm-wb6v.4 ([e3e6199](https://github.com/rsionnach/nthlayer-bench/commit/e3e619963a95852803b262ccd3574a41096cabeb))
* name the 5.25.0 floor in the dependency comment · opensrm-uvay ([98d036e](https://github.com/rsionnach/nthlayer-bench/commit/98d036ecd82537dd8006552a43bfd938133135b9))

## [1.12.0](https://github.com/rsionnach/nthlayer-bench/compare/v1.11.0...v1.12.0) (2026-12-15)


### Features

* approve a remediation proposal from the Bench (opensrm-bjay) ([260c061](https://github.com/rsionnach/nthlayer-bench/commit/260c06100c730a7c44c590a7809d3bec85df4d96))


### Code Refactoring

* fold in the advisory notes · opensrm-bjay ([5505cc1](https://github.com/rsionnach/nthlayer-bench/commit/5505cc1231b5c87ad72745c1a2031d0b2899a102))

## [1.11.0](https://github.com/rsionnach/nthlayer-bench/compare/v1.10.0...v1.11.0) (2026-12-14)


### Features

* show the operator's own notes by name (opensrm-ss3b) ([219076c](https://github.com/rsionnach/nthlayer-bench/commit/219076cf0f549e3ce0dbc82fced9dddc3f5f2a44))


### Code Refactoring

* never mark authorless notes as yours (opensrm-ss3b) ([3b1fc55](https://github.com/rsionnach/nthlayer-bench/commit/3b1fc557c89f1bd8b9fcd8875681b74e9ed73989))


### Documentation

* cite rulings by bead, not by name (opensrm-01sf) ([9e95426](https://github.com/rsionnach/nthlayer-bench/commit/9e9542608c5a9def509fb079604df004bd708eda))
* one citation form for the 5rjv rulings (opensrm-01sf) ([2835689](https://github.com/rsionnach/nthlayer-bench/commit/283568972d9a98572e78b7a875c0d8d4512fd2fd))

## [1.10.0](https://github.com/rsionnach/nthlayer-bench/compare/v1.9.0...v1.10.0) (2026-12-14)


### Features

* Bench operator identity from --operator (opensrm-4ohq) ([b567e24](https://github.com/rsionnach/nthlayer-bench/commit/b567e2444813de8c16d7dc280632de15b0f9d01c))
* hash the Bench operator in core by default (opensrm-mww9) ([559e907](https://github.com/rsionnach/nthlayer-bench/commit/559e907259a0a9de3bf31f64ee9e9f731557d9c8))


### Bug Fixes

* advisory fold-ins for the operator identity (opensrm-4ohq) ([448daee](https://github.com/rsionnach/nthlayer-bench/commit/448daeef1f407ce91091835b3afcec15c27255ff))


### Code Refactoring

* name BenchApp's identity, clarify hashing (opensrm-mww9) ([dc23b00](https://github.com/rsionnach/nthlayer-bench/commit/dc23b0058dd6c1601c7083f5104cb760f5c81932))

## [1.9.0](https://github.com/rsionnach/nthlayer-bench/compare/v1.8.0...v1.9.0) (2026-12-14)


### Features

* reject a remediation proposal and close its case (opensrm-5rjv) ([b418620](https://github.com/rsionnach/nthlayer-bench/commit/b418620c95f6bbd8cfae34f18e2be44970b047ae))
* show core's refusal reason, log rejects · opensrm-58bj ([10c7e63](https://github.com/rsionnach/nthlayer-bench/commit/10c7e633ae3f5873e92e38e113b99b74b6994997))


### Bug Fixes

* reject reads core's override_not_open code (opensrm-c5ik) ([b1e2c61](https://github.com/rsionnach/nthlayer-bench/commit/b1e2c618c4e8076c8b6700cc3e79704d919ac72e))


### Documentation

* advisory fold-ins for the not-open 422 (opensrm-c5ik) ([9286ee9](https://github.com/rsionnach/nthlayer-bench/commit/9286ee92387979be26863c3e087539cfbc3fbefd))

## [1.8.0](https://github.com/rsionnach/nthlayer-bench/compare/v1.7.20...v1.8.0) (2026-12-12)


### Features

* show threshold evaluations and breach bounds (opensrm-56ks) ([1a25de9](https://github.com/rsionnach/nthlayer-bench/commit/1a25de96037cc2befbd153c36e5735d031b46d1a))


### Bug Fixes

* post-incident accuracy reads core's derived outcome (opensrm-i0jq) ([30f8f86](https://github.com/rsionnach/nthlayer-bench/commit/30f8f86635f1fde5d277da58a312bbae49d4a03a))


### Documentation

* fold in advisory wording fixes (opensrm-i0jq) ([1dd00b0](https://github.com/rsionnach/nthlayer-bench/commit/1dd00b0952afcf004e0070071bfb7d7238baf155))

## [1.7.20](https://github.com/rsionnach/nthlayer-bench/compare/v1.7.19...v1.7.20) (2026-12-08)


### Bug Fixes

* nthlayer-common floor is 5.16.0, the version tested (opensrm-onrc) ([dc5c8e0](https://github.com/rsionnach/nthlayer-bench/commit/dc5c8e0ee4e2cb5c02d55f76f83f851f5775c939))
* require nthlayer-common 5.17.0 (opensrm-hnkj) ([4a8f903](https://github.com/rsionnach/nthlayer-bench/commit/4a8f9033f7e8d6c40580f534e50ed0b45a328a97))


### Documentation

* README stops claiming approve/reject and lease writes ([4eb0ec4](https://github.com/rsionnach/nthlayer-bench/commit/4eb0ec495c4acf5141bdbe55a2b2aec9687292cc))

## [1.7.19](https://github.com/rsionnach/nthlayer-bench/compare/v1.7.18...v1.7.19) (2026-11-04)


### Bug Fixes

* require nthlayer-common 5.12.0 ([db45768](https://github.com/rsionnach/nthlayer-bench/commit/db45768fab7484d3f5ecce659862d2f18f0fa6a3))

## [1.7.18](https://github.com/rsionnach/nthlayer-bench/compare/v1.7.17...v1.7.18) (2026-11-02)


### Bug Fixes

* require nthlayer-common 5.11.0 ([3b0cd69](https://github.com/rsionnach/nthlayer-bench/commit/3b0cd698aef93ff640efa8e7efabdc0c12d65850))
* require nthlayer-common 5.11.0 ([a92a134](https://github.com/rsionnach/nthlayer-bench/commit/a92a134b78f4f3a8f8028749ae321660ed54cab2))

## [1.7.17](https://github.com/rsionnach/nthlayer-bench/compare/v1.7.16...v1.7.17) (2026-11-02)


### Bug Fixes

* require nthlayer-common 5.10.1 ([14fb1ed](https://github.com/rsionnach/nthlayer-bench/commit/14fb1ed06a475ba4510eaa1a833b40c7ede3b181))
* require nthlayer-common 5.10.1 ([8042a4a](https://github.com/rsionnach/nthlayer-bench/commit/8042a4abb9354b6d19e22f70a0f194e4a3a04dbd))

## [1.7.16](https://github.com/rsionnach/nthlayer-bench/compare/v1.7.15...v1.7.16) (2026-11-02)


### Bug Fixes

* require nthlayer-common 5.10.0 ([cd84acb](https://github.com/rsionnach/nthlayer-bench/commit/cd84acbb4c3e36d0bd4adc0928469f1f3b6a8bca))
* require nthlayer-common 5.10.0 ([425380e](https://github.com/rsionnach/nthlayer-bench/commit/425380e39be3f995adcf1e42eea3182480f30fcd))

## [1.7.15](https://github.com/rsionnach/nthlayer-bench/compare/v1.7.14...v1.7.15) (2026-11-01)


### Bug Fixes

* require nthlayer-common 5.9.1 ([3401dd7](https://github.com/rsionnach/nthlayer-bench/commit/3401dd7c845089e718859ba0eaa7e9c0c9d3fa5f))
* require nthlayer-common 5.9.1 ([63b3809](https://github.com/rsionnach/nthlayer-bench/commit/63b380994007ffa7cdffc06b95f3517dbb539b99))

## [1.7.14](https://github.com/rsionnach/nthlayer-bench/compare/v1.7.13...v1.7.14) (2026-11-01)


### Bug Fixes

* require nthlayer-common 5.9.0 ([525909e](https://github.com/rsionnach/nthlayer-bench/commit/525909e8303163a655d4c1039cb7224a3f1601df))
* require nthlayer-common 5.9.0 ([eaa2793](https://github.com/rsionnach/nthlayer-bench/commit/eaa2793c2bf256b40a88223bc8f01bd7f5325ee7))

## [1.7.13](https://github.com/rsionnach/nthlayer-bench/compare/v1.7.12...v1.7.13) (2026-10-31)


### Bug Fixes

* require nthlayer-common 5.8.1 ([01c728d](https://github.com/rsionnach/nthlayer-bench/commit/01c728daf80a6e6cd01723df71f5704ab60ab680))
* require nthlayer-common 5.8.1 ([b733d94](https://github.com/rsionnach/nthlayer-bench/commit/b733d947f2848f617d84d0cf5c7b7598dc4ef340))

## [1.7.12](https://github.com/rsionnach/nthlayer-bench/compare/v1.7.11...v1.7.12) (2026-10-31)


### Bug Fixes

* ship the Apache-2.0 LICENSE and declare it in package metadata (opensrm-bqfj) ([fa92b30](https://github.com/rsionnach/nthlayer-bench/commit/fa92b30d1a139894cb8db79b12f52720fc443430))
* ship the Apache-2.0 LICENSE and declare it in package metadata (opensrm-bqfj) ([8c70cdc](https://github.com/rsionnach/nthlayer-bench/commit/8c70cdc5466d809c5f9ed8600cd0870a825ff6da))

## [1.7.11](https://github.com/rsionnach/nthlayer-bench/compare/v1.7.10...v1.7.11) (2026-10-29)


### Bug Fixes

* require nthlayer-common 5.8.0 (opensrm-wo62.4.13) ([616cc0d](https://github.com/rsionnach/nthlayer-bench/commit/616cc0dfa773c76cd4539d47035d45e39e80313c))
* require nthlayer-common 5.8.0 (opensrm-wo62.4.13) ([80426a8](https://github.com/rsionnach/nthlayer-bench/commit/80426a8952f078572d849e8e4fda22b6a5394b03))

## [1.7.10](https://github.com/rsionnach/nthlayer-bench/compare/v1.7.9...v1.7.10) (2026-10-28)


### Bug Fixes

* require nthlayer-common 5.6.0 (opensrm-wo62.4.1) ([c08236e](https://github.com/rsionnach/nthlayer-bench/commit/c08236e2429c98f1b580c11ad2ddf8ea1875b8e7))
* require nthlayer-common 5.6.0 (opensrm-wo62.4.1) ([71671c7](https://github.com/rsionnach/nthlayer-bench/commit/71671c7c19605aceaf303203f2f1dd051ba5aedc))
* require nthlayer-common 5.7.0 (opensrm-wo62.4.7) ([92d75aa](https://github.com/rsionnach/nthlayer-bench/commit/92d75aae2374d007f12154f1e51606bfc781e764))
* require nthlayer-common 5.7.0 (opensrm-wo62.4.7) ([1419c58](https://github.com/rsionnach/nthlayer-bench/commit/1419c58a324426682928c471934e589ae4f5ef12))

## [1.7.9](https://github.com/rsionnach/nthlayer-bench/compare/v1.7.8...v1.7.9) (2026-10-27)


### Dependencies

* require nthlayer-common 5.5.0 (opensrm-wo62.1) ([57caf63](https://github.com/rsionnach/nthlayer-bench/commit/57caf637f6e955e51b1efb4197b99248b28be463))

## [1.7.8](https://github.com/rsionnach/nthlayer-bench/compare/v1.7.7...v1.7.8) (2026-10-24)


### Dependencies

* require nthlayer-common 5.4.0 (opensrm-wo62.1) ([6f06854](https://github.com/rsionnach/nthlayer-bench/commit/6f06854946368f37f22f5f82631320d77e608ecd))

## [1.7.7](https://github.com/rsionnach/nthlayer-bench/compare/v1.7.6...v1.7.7) (2026-10-23)


### Dependencies

* require nthlayer-common 5.3.1 (opensrm-dww5) ([73b3bcf](https://github.com/rsionnach/nthlayer-bench/commit/73b3bcfc987406338cda3815bcd82f0d76330d12))

## [1.7.6](https://github.com/rsionnach/nthlayer-bench/compare/v1.7.5...v1.7.6) (2026-10-23)


### Dependencies

* require nthlayer-common 5.3.0 (opensrm-pnmv) ([7e03e2d](https://github.com/rsionnach/nthlayer-bench/commit/7e03e2de3528a9170982eb99c47cfe75ddb3d5ef))

## [1.7.5](https://github.com/rsionnach/nthlayer-bench/compare/v1.7.4...v1.7.5) (2026-10-21)


### Dependencies

* require nthlayer-common 5.2.0 (opensrm-g35i) ([ec1efa4](https://github.com/rsionnach/nthlayer-bench/commit/ec1efa4a0bda2cb0f0071105cad5de9fe67bc5b0))

## [1.7.4](https://github.com/rsionnach/nthlayer-bench/compare/v1.7.3...v1.7.4) (2026-10-12)


### Dependencies

* require nthlayer-common 5.0.0 (opensrm-7zpz) ([aaff2ef](https://github.com/rsionnach/nthlayer-bench/commit/aaff2efb5b279031ed10cd05a602138183a04b39))

## [1.7.3](https://github.com/rsionnach/nthlayer-bench/compare/v1.7.2...v1.7.3) (2026-10-11)


### Dependencies

* require nthlayer-common 4.0.0 (opensrm-4zdc) ([a2be80a](https://github.com/rsionnach/nthlayer-bench/commit/a2be80a5536a4ecf590772d81417435827211e2d))

## [1.7.2](https://github.com/rsionnach/nthlayer-bench/compare/v1.7.1...v1.7.2) (2026-10-06)


### Bug Fixes

* **deps:** declare compatibility with nthlayer-common 3.0.0 ([d539e39](https://github.com/rsionnach/nthlayer-bench/commit/d539e3997cc5f4f93f79072c1ace59ff355cb1e9))
* **deps:** declare compatibility with nthlayer-common 3.0.0 ([b4c69fd](https://github.com/rsionnach/nthlayer-bench/commit/b4c69fd0e20db52eb7b4f1a0cfef3b20f4e44077))

## [1.7.1](https://github.com/rsionnach/nthlayer-bench/compare/v1.7.0...v1.7.1) (2026-09-27)


### Bug Fixes

* declare the nthlayer-common range this repo is actually tested against ([deb4b3e](https://github.com/rsionnach/nthlayer-bench/commit/deb4b3ee96b561c9c2248ecc246a33dce92ef5df))
* declare the nthlayer-common range this repo is actually tested against (opensrm-p3bm) ([d526936](https://github.com/rsionnach/nthlayer-bench/commit/d52693644657dd8476f88b7624a846eb00d272a5))


### Documentation

* add contributing guide (opensrm-tu04.4) ([16d89bf](https://github.com/rsionnach/nthlayer-bench/commit/16d89bfeeeb885b0fd251eceae9e1f7ef5433aaf))
* link to ecosystem testing conventions (opensrm-2wkc) ([0d2f08e](https://github.com/rsionnach/nthlayer-bench/commit/0d2f08ef73ab495336d7bdb398d13207bb7017e8))
* **tests:** attribute the silent-skip precedent to the repos it happened in ([5f471f6](https://github.com/rsionnach/nthlayer-bench/commit/5f471f693ae5fdb574592e89207623e3558e3e18))
* **tests:** attribute the silent-skip precedent to the repos it happened in ([ae28cd3](https://github.com/rsionnach/nthlayer-bench/commit/ae28cd38ba7aa29374ad370f90922b1eabddfd4e))
* thin CLAUDE.md; move detail to AGENTS.md + docs/ ([7301b57](https://github.com/rsionnach/nthlayer-bench/commit/7301b573de6221c431c77b366cba1b7382b6e395))

## [1.7.0](https://github.com/rsionnach/nthlayer-bench/compare/v1.6.0...v1.7.0) (2026-06-01)


### Features

* **post_incident:** surface mutation-style override attribution · opensrm-jmy.19 ([65ba2bc](https://github.com/rsionnach/nthlayer-bench/commit/65ba2bcd12a8600cbfe982323907bb301962ba2d))


### Bug Fixes

* **ci:** add tag-push + workflow_dispatch triggers to release.yml ([dbf2d39](https://github.com/rsionnach/nthlayer-bench/commit/dbf2d3974f63a6494632723a6b74e8a7f6e0cd5c))


### Code Refactoring

* read version from importlib.metadata, not source literals ([5bf10a8](https://github.com/rsionnach/nthlayer-bench/commit/5bf10a8de1161ca68376612bbca479d0889e7fbe))


### Documentation

* **CLAUDE.md:** catch up auto-memory drift from prior bead sessions ([d7a5817](https://github.com/rsionnach/nthlayer-bench/commit/d7a58170c6235c9bef2d79699172755d059adada))

## [1.6.0](https://github.com/rsionnach/nthlayer-bench/compare/v1.5.0...v1.6.0) (2026-05-10)


### Features

* smoke-test gate before PyPI publish ([95cff44](https://github.com/rsionnach/nthlayer-bench/commit/95cff44f1a7d03169bf862d1db092f20efa602e2))


### Documentation

* add README — Tier 3 operator TUI overview ([3390e36](https://github.com/rsionnach/nthlayer-bench/commit/3390e36648387bacd97fe197a418d430ba6e875d))
* **CLAUDE.md:** document release-please integration ([36abe2b](https://github.com/rsionnach/nthlayer-bench/commit/36abe2b7e92b91c911b339b6551f9fd2544bff54))
* **CLAUDE.md:** document Renovate config (Phase 4) ([e41bb56](https://github.com/rsionnach/nthlayer-bench/commit/e41bb56d5c4fec32ea5e4d1e624d991df4190ade))
* **CLAUDE.md:** document smoke-test gate (Phase 2) ([009249e](https://github.com/rsionnach/nthlayer-bench/commit/009249e971e4b171a80a1582b06005b217f75e82))
* **claude:** repoint stale ecosystem refs to nthlayer/docs/superpowers/ ([ca43255](https://github.com/rsionnach/nthlayer-bench/commit/ca432550cc962171789ee31a5c97c767b1f137ba))

## v1.5.0 — 2026-05-03

First lockstep release with the rest of the v1.5 ecosystem. Phase 5
landed minor changes here:

**`verdict_type=operator_note` on operator-note submissions**
(opensrm-saun.1.2). `sre/reasoning_capture.py:build_operator_note_verdict`
now sets `verdict.verdict_type = "operator_note"` (matching the RBAC §10
canonical verdict-type taxonomy). The verdict's `subject.type` remains
`"custom"` because `operator_note` is not in `VALID_SUBJECT_TYPES`; the
typed column is what core's `GET /verdicts?type=operator_note` filter
reads.

**Test fixture compat with `to_dict(Verdict)`'s wire-canonical rename**
(opensrm-saun.1.2). `tests/test_sre_reasoning_capture.py` previously
asserted `payload["verdict_type"]`; updated to `payload["type"]`
following the `to_dict()` rename in `nthlayer-common`. The verdict
dataclass keeps its internal field name; the wire format uses the
HTTP-canonical name.

The bench logic layer was not otherwise touched in Phase 5 — the saun.1
three-tier integration test verified bench's read path (via
`sre.case_bench.fetch_case_bench`) works through core's HTTP API
end-to-end. The widget rendering layer is unit-tested separately.

## Provenance

`nthlayer-bench` is the Tier 3 (operator interface) process in the three-tier
NthLayer architecture decided 2026-04-21
([`docs/superpowers/specs/2026-04-21-spec-revision-summary.md`][spec-revision] in the
`opensrm` repo). It is one of the three new repositories created as part of the
six-repo consolidation
([`docs/superpowers/specs/2026-04-21-repo-consolidation-recommendation.md`][consol]).

A Textual TUI for SREs to interact with NthLayer: situation board, case bench
with paging brief / post-incident review, manual approve/reject for AWAITING_APPROVAL
incidents, on-call status, change-freeze view. Communicates with `nthlayer-core`
via HTTP API only — no direct SQLite access.

## Build sequence (epic-level)

The contents of this initial commit reflect the **Phase 4 scaffolding** of the
v1.5 epic plan
([`docs/superpowers/plans/2026-04-21-nthlayer-v1.5-epic-tree.md`][v15-plan]):
the Textual app skeleton, CLI entry point, and minimum viable structure to
host upcoming P4-B / P4-C / P4-D work.

The bulk of the bench's screens / panels / interaction surfaces is forthcoming
in dedicated P4 beads. The current state is intentionally early — the structural
shape needs to be in place before screens are wired.

## What is in this initial commit

- `src/nthlayer_bench/app.py` — Textual `App` skeleton.
- `src/nthlayer_bench/cli.py` — `nthlayer-bench` entry point.
- `src/nthlayer_bench/__init__.py` — Package marker.
- `pyproject.toml` — depends on `nthlayer-common` (for `CoreAPIClient`),
  `textual`. Console script: `nthlayer-bench = "nthlayer_bench.cli:main"`.
- `tests/` — minimal placeholder; meaningful tests arrive as screens land.

## Things deliberately NOT yet in this repo

- **Situation board.** Live status of all open cases, grouped by service, with
  staleness thresholds (10s case list, 120s situation board, 60s heartbeat).
- **Case bench.** Detailed view per case: paging brief, investigation timeline,
  proposed remediation, approve/reject buttons.
- **Reasoning capture.** When an operator approves/rejects, capture the reason
  in an `operator_note` verdict so post-incident review has the human signal.
- **SRE operator commands** ported from the deprecated `nthlayer-respond` repo:
  `oncall`, `brief`, `shift-report`, `suppress`, `post-incident`, `delegate`.
  Inventory and bench-equivalent shape:
  `opensrm/docs/superpowers/specs/2026-04-26-respond-sre-cli-inventory-for-bench.md`.
  Demo-prioritised: `brief` and `post-incident` first.
- **textual-serve SaaS delivery.** v2. v1.5 ships local-terminal only.

## How this repo evolves

- **P4-B** — situation board screen.
- **P4-C** — case bench screen (incident detail).
- **P4-D** — reasoning capture for operator decisions.
- **P4-E** — port operator commands from legacy nthlayer-respond
  (priority order in the inventory doc above).
- **v2** — textual-serve for hosted SaaS delivery.

[spec-revision]: ../opensrm/docs/superpowers/specs/2026-04-21-spec-revision-summary.md
[consol]: ../opensrm/docs/superpowers/specs/2026-04-21-repo-consolidation-recommendation.md
[v15-plan]: ../opensrm/docs/superpowers/plans/2026-04-21-nthlayer-v1.5-epic-tree.md
