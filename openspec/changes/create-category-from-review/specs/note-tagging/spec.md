## MODIFIED Requirements

### Requirement: Category registry without a fallback category
The system SHALL maintain a registry of categories ("boxes"). Each category SHALL have a permanent UUID identifier, an editable name,
a kind (`journal`, `article` or `project`), a description, an origin (`seed`, `suggested` or `human`) and an active flag. There SHALL be
no separate slug: the UUID is the stable identifier and the name is the human-readable label. Names SHALL be unique,
case-insensitively, across active and inactive categories. The initial seed set SHALL be exactly **Journal** (kind `journal`),
**Article** (kind `article`) and **VoiceIntake** (kind `project`). The system SHALL NOT provide or accept a catch-all category: the
reserved list (`other, misc, miscellaneous, uncategorized, uncategorised, general, unknown, none`, fixed in code, not configuration)
is rejected case-insensitively by the API, the UI and the classifier validator, and enforced by a database CHECK constraint.
Origin `seed` is the migration seed, `suggested` is a category created by accepting a classifier proposal, and `human` is a category
created on the Categories page or authored by the reviewer during a create-and-assign decision.

#### Scenario: Fresh install
- **WHEN** the database is initialized
- **THEN** exactly three active categories exist: Journal, Article and VoiceIntake (kind `project`), all with origin `seed`

#### Scenario: Reviewer-authored category
- **WHEN** a reviewer creates and assigns a valid category from a pending high-confidence suggestion
- **THEN** the new category has origin `human` and is available to future classifications

#### Scenario: Catch-all rejected
- **WHEN** a category is created or renamed through the API or the UI to a name on the reserved list (any letter case)
- **THEN** the change is rejected with HTTP 422 and field error `reserved_name`

#### Scenario: Duplicate name rejected
- **WHEN** a category is created or renamed to `journal` while a category named `Journal` exists (active or not)
- **THEN** the change is rejected with HTTP 422 and field error `duplicate_name`

#### Scenario: Rename keeps identity
- **WHEN** the user renames `VoiceIntake` to `Voice Intake`
- **THEN** the category keeps its UUID, all existing suggestions, reviews and assignments still point to it, and its version increases by 1
