# Use your own data

## The easy way: in the browser

Choose **Use your own data** in the list at the top of the dashboard, or drop your CSV files on
`start.bat`. Then:

1. Answer the question if more than one column could be the outcome.
2. Look at what each column is for, and correct it from the list beside it. For the lowest and highest
   value, write what is possible for anybody. Numbers copied from the data can reveal one person.
3. If rows have mistakes, they are listed with their line. Correct the file, or leave those rows out.
4. Fill in who builds the model, where people can ask, and the exact text they agreed to. Press start.

The files are read into memory and not copied to disk. What stays is in `workspace/<name>/`: the
settings, the records, encrypted with one key per person, and the list of consent IDs. To remove a project that you
only tried, close the program and delete that folder.

Files with commas, semicolons or tabs all work, also when an older Excel saved them. An Excel workbook
(.xlsx) has to be saved as CSV first.

## The same in the terminal

```
start.bat new clinic-a.csv clinic-b.csv --label diabetes --out my-project
```

With one file for everybody, add `--by hospital`, where `hospital` is the column that names the
organisation. The program works out which columns are consent, identity, outcome and features, and
writes a `project.json`. It says what it left out and why. The files must already say who agreed and when.

**It is a guess, so it is marked `"checked": false` and will not run yet.** Put in the notice people really
saw. Take `min` and `max` from general knowledge: numbers copied from the data can reveal something about
one person. Remove fields you do not need. Then set `checked` to `true`.

## The other way: start from an example

```
start.bat template --out my-project            (elsewhere: python -m consenttrace template --out my-project)
start.bat serve --project my-project --open    (or drop the folder on start.bat)
```

The first command writes a small working project with made-up people. Change it step by step.

## project.json

| Key | What to write |
|---|---|
| `name` | Short, small letters and dashes. New terms need a new name, because people agreed to the old ones. |
| `sector` | `health`, `finance`, or leave it out. It picks the sector rules in the report. |
| `consumer`, `contact` | Who builds the model, and where people send questions. |
| `providers` | At least two organisations, each with its own CSV file. |
| `features` | The fields used for training. Give `values`, or `min` and `max` from general knowledge, not from the data. `log` suits amounts with a long tail. |
| `label` | The outcome to predict, 0 or 1. For other words add `"yes": "positive", "no": "negative"`. |
| `groups` | Fields to compare for fairness. |
| `columns` | Optional. Your own column names, such as `{"consent": "Agreed?"}`. |
| `identity` | Optional. More columns that identify people. They are used only to mask the note. |
| `masks` | Optional. Your own ID formats to mask in notes: `[{"name": "WARD_NUMBER", "pattern": "W-\\d+"}]`. |
| `missing` | Optional. Words that mean nothing is known, such as `["NA"]`. |
| `ageField` | Optional. The feature that holds the age, so that children are refused. A feature named `age` is found by itself. |
| `settings` | Optional. See below. |
| `skipBadRows` | Optional. `true` leaves out rows with a mistake. Otherwise the first one stops everything. |
| `noticeShown` | **The exact words people agreed to**, per language. It is kept as evidence. |
| `purposeText`, `fieldText`, `useText` | The words of the new notice, for people who renew or join. |

A feature can also be read from a free-text `note` column: `"fromNote": "HbA1c (\\d+\\.?\\d*)"`. The note
is masked, the number is taken, and the note is discarded.

## Settings

Anything left out keeps its default. The choices go into the signed contract, so changing them later
needs a new project name.

| Setting | Default | Meaning |
|---|---|---|
| `consentDays`, `remindDays` | 365, 30 | How long a consent lasts, and when the reminder starts |
| `useLimits` | `[2, 5]` | The limits on training steps a person can pick |
| `rebuildWithinDays` | 30 | The deadline to rebuild after a withdrawal |
| `afterExpiry` | `leave` | A consent that ran out leaves the next release. `stay` lets it stay until the person withdraws |
| `releaseApproval` | false | `true`: a colleague must approve each new model before it is used |
| `logDays` | 365 | How long the access log and the messages to systems are kept. 365 at least |
| `sealDays` | 365 | How long a withdrawn record stays sealed. 0, or at least 365 |
| `answerWithinDays` | 90 | The deadline to answer people. 90 is the legal maximum |
| `privacyLimit`, `noise` | 3.0, 4.0 | The privacy limit (epsilon) and the noise |
| `parts`, `steps`, `learningRate` | by size, 60, 2.0 | Up to 999 rows give 1 part, up to 2,999 give 2, more give 4 |
| `model` | `logistic` | Or `network` |
| `fairnessGap`, `smallestGroup` | 0.1, 40 | When a gap between groups is flagged, and the smallest group shown |
| `syntheticRows`, `dataLocation` | 2000, India | |

With one part, any withdrawal from it pauses the whole model until it is rebuilt.

## The CSV files

One row per person, saved as UTF-8 ("CSV UTF-8" in Excel). Besides the features and the label:

| Column | Meaning |
|---|---|
| `person_id` | Your own number for the person. Optional, but needed to notice someone who is already in. |
| `consent` | yes or no. A row without a yes is refused and not stored. |
| `consent_date` | When they agreed, like 2026-05-31 or 31-05-2026. |
| `consent_expires` | Optional. Otherwise one year after the date. |
| `adult` | yes or no. Empty counts as no, and children are refused. Without this column, the age field decides. |
| `synthetic` | Did they also agree to synthetic data? Empty counts as no. |
| `language`, `max_steps` | Optional: the language of the notice, and a limit on training steps. |
| `name`, `phone`, `email`, `address`, `aadhaar`, `note` | Optional. The first five are used only to mask the note, and are not stored. |

Every cell is checked before anything is stored, and a problem names the file and line. At least 200
people with a consent are needed, and a few thousand for a useful model.

The same person twice in one file is refused, because one of the two consents could outlive a
withdrawal. The program compares `person_id`, `aadhaar`, and `name` with `phone` or `email`. Without
any of these it cannot tell. The same person at two organisations counts as two separate consents.

## More people later

Put only the new people in a CSV with the same columns. In the dashboard, open People, then "Add from
a file". Or close the dashboard and run:

```
start.bat add new-people.csv --provider clinic-a --project my-project
```

For a project made in the browser, the folder is `workspace/<name>`.

Then open the dashboard and choose "Train again with them".

## Good to know

- `workspace/<name>/consent-ids/` holds one file per provider with the consent ID for each line and `person_id`. Each
  provider needs it to find its own people. The search under People uses it, so you can type your own
  number for a person. Give it to nobody else.
- Imported consents are marked as imported. The program cannot check that the file tells the truth.
- For consents given earlier, the Act asks for a fresh notice as soon as you can (s.5(2)). Each
  person's page shows the full notice and lets them renew.
- The trial withdrawal button is off, so nobody's real consent is ended by a click.
- This is a prototype without an outside security review. Try it with made-up or test data first.
