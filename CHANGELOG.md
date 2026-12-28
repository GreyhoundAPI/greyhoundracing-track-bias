# Changes

## 1.1.0

- **Every race is read.** The tool went by page numbers, and the API counts no further than 2,000 races, so a year stopped there and was called complete. It goes by the API's cursor now, 50 races a page, until there is no more. A year of British racing is about 930 calls.
- Files of earlier versions are not used any more, since they can be short without saying so. `status` says how many there are.
- A download that is cut off goes on where it stopped, and a server error or a lost connection is tried again.
- A count that ends at 2,000 is shown as "2,000 or more". The time left is worked out from the day that has been reached.
- After a download only the range that was asked for is counted, not everything on disk. `bias` by itself still takes all of it.
- Ireland: `--region IE`. `--all` is every region, and `--both` still works.
- The choice of a region shows how many tracks race there now, from the API, in place of numbers typed in.
- The help says what a free key reads: yesterday.
