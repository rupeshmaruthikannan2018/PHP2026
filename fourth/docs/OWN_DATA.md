# Use your own data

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
| `label` | The outcome to predict, 0 or 1. |
| `groups` | Fields to compare for fairness. |
| `noticeShown` | **The exact words people agreed to**, per language. It is kept as evidence. |
| `purposeText`, `fieldText`, `useText` | The words of the new notice, for people who renew or join. |

A feature can also be read from a free-text `note` column: `"fromNote": "HbA1c (\\d+\\.?\\d*)"`. The note
is masked, the number is taken, and the note is discarded.

## The CSV files

One row per person, saved as UTF-8 ("CSV UTF-8" in Excel). Besides the features and the label:

| Column | Meaning |
|---|---|
| `person_id` | Your own number for the person. Optional, but needed to notice someone who is already in. |
| `consent` | yes or no. A row without a yes is refused and not stored. |
| `consent_date` | When they agreed, like 2026-05-31 or 31-05-2026. |
| `consent_expires` | Optional. Otherwise one year after the date. |
| `adult` | yes or no. Empty counts as no, and children are refused. |
| `synthetic` | Did they also agree to synthetic data? Empty counts as no. |
| `language`, `max_steps` | Optional: the language of the notice, and a limit on training steps. |
| `name`, `phone`, `email`, `address`, `aadhaar`, `note` | Optional. The first five are used only to mask the note, and are not stored. |

Every cell is checked before anything is stored, and a problem names the file and line. At least 200
people with a consent are needed, and a few thousand for a useful model.

The same person twice in one file is refused, because one of the two consents could outlive a
withdrawal. The program compares `person_id`, `aadhaar`, and `name` with `phone` or `email`. Without
any of these it cannot tell. The same person at two organisations counts as two separate consents.

## More people later

Put only the new people in a CSV with the same columns, close the dashboard, and run:

```
start.bat add new-people.csv --provider clinic-a --project my-project
```

Then open the dashboard and choose "Train again with them".

## Good to know

- `workspace/<name>/consent-ids/` holds one file per provider with the consent ID for each line and `person_id`. Each
  provider needs it to find its own people. Give it to nobody else.
- Imported consents are marked as imported. The program cannot check that the file tells the truth.
- For consents given earlier, the Act asks for a fresh notice as soon as you can (s.5(2)). Each
  person's page shows the full notice and lets them renew.
- The trial withdrawal button is off, so nobody's real consent is ended by a click.
- This is a prototype without an outside security review. Try it with made-up or test data first.
