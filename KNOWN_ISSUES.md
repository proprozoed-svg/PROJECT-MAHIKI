# Known issues

## Memory consent and corrections (PR #38)

- **Detection is keyword and pattern based.** A sensitive fact that uses none of the listed words is stored
  as an ordinary fact, and a harmless fact with a listed word is held for your yes.
- **Held text is not encrypted** in the memory database.
- **No per-person identity yet.** "Owner" means the trusted `user` author. Real multi-user needs an identity
  from the server layer.
- **Yes and no for held facts go through chat only** ("yes #N" / "no #N"). No screen or button yet.
